import { useEffect, useRef, useState } from "react";
import { api, type HealthResponse, type LeadSummaryItem, type TodayResponse } from "./api";

interface TodayScreenProps {
  onStartCalling: () => void;
  onNavigateUrl?: (url: string) => void;
  onToast: (msg: string) => void;
}

type DrilldownState =
  | { title: string; kind: "leads"; items: LeadSummaryItem[]; total: number; drillUrl: string }
  | { title: string; kind: "dead_letters"; items: HealthResponse["dead_letters"] }
  | { title: string; kind: "email_setup" }
  | null;

function badgeClass(state: string): string {
  const s = state.toLowerCase();
  if (s === "on" || s === "ok" || s === "manual_only") return "state-badge ok";
  if (s === "blocked") return "state-badge danger";
  return "state-badge warn";
}

function pillLabel(state: string): string {
  if (state === "on") return "On";
  if (state === "manual_only") return "Manual only";
  if (state === "approval_only") return "Approval-only";
  if (state === "blocked") return "Blocked";
  if (state === "not_connected") return "Not connected";
  if (state === "paused") return "Paused";
  return state;
}

export function TodayScreen({ onStartCalling, onNavigateUrl, onToast }: TodayScreenProps) {
  const [data, setData] = useState<TodayResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busyPause, setBusyPause] = useState(false);
  const [drilldown, setDrilldown] = useState<DrilldownState>(null);
  const [drillBusy, setDrillBusy] = useState(false);
  const dialogRef = useRef<HTMLDialogElement>(null);

  async function refresh() {
    setLoading(true);
    setError("");
    try {
      const res = await api.getToday();
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load Today overview.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refresh();
  }, []);

  useEffect(() => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    if (drilldown && !dlg.open) dlg.showModal();
    if (!drilldown && dlg.open) dlg.close();
  }, [drilldown]);

  async function togglePause() {
    if (!data) return;
    setBusyPause(true);
    try {
      if (data.status_line.global_paused) {
        await api.resumeSystem();
        onToast("System resumed.");
      } else {
        await api.pauseSystem("Paused manually from Today screen");
        onToast("Outreach paused.");
      }
      await refresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not update pause state.");
    } finally {
      setBusyPause(false);
    }
  }

  async function openDrilldownUrl(title: string, drilldownUrl: string, signalIds?: string[]) {
    setDrillBusy(true);
    try {
      if (drilldownUrl === "/health") {
        const h = await api.getHealth();
        setDrilldown({ title, kind: "dead_letters", items: h.dead_letters });
        return;
      }
      const qIndex = drilldownUrl.indexOf("?");
      const params = new URLSearchParams(qIndex >= 0 ? drilldownUrl.slice(qIndex + 1) : "");
      if (!params.has("filter") && signalIds && signalIds.length > 0) {
        params.set("ids", signalIds.slice(0, 50).join(","));
      }
      if (drilldownUrl.startsWith("/opportunities")) {
        params.set("filter", "hot");
      }
      params.set("limit", "40");
      const res = await api.getLeadsByUrl(params);
      setDrilldown({ title, kind: "leads", items: res.items, total: res.total, drillUrl: `/leads?${params.toString()}` });
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not load records.");
    } finally {
      setDrillBusy(false);
    }
  }

  async function handleDeadLetterAction(id: number, kind: "retry" | "resolve") {
    try {
      if (kind === "retry") {
        await api.retryDeadLetter(id);
        onToast("Retried failed item.");
      } else {
        await api.resolveDeadLetter(id);
        onToast("Marked failed item resolved.");
      }
      const h = await api.getHealth();
      setDrilldown({ title: "Failed items needing attention", kind: "dead_letters", items: h.dead_letters });
      await refresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Action failed.");
    }
  }

  if (loading && !data) {
    return (
      <section className="panel loading-skeleton-shell" aria-live="polite">
        <h1 className="page-title">Today</h1>
        <p className="meta-line">Loading live console telemetry...</p>
      </section>
    );
  }

  if (error || !data) {
    return (
      <section className="panel" role="alert">
        <h1 className="page-title">Today</h1>
        <p className="status-sentence">{error || "Could not connect to backend."}</p>
        <button type="button" className="btn-primary" onClick={() => void refresh()}>
          Try again
        </button>
      </section>
    );
  }

  const droppedAtGate = data.funnel[0];
  const excludedAfterClassify = data.funnel[1];

  return (
    <>
      <div className="page-header-row">
        <h1 className="page-title">Today</h1>
        <button type="button" className="btn-ghost" onClick={() => void refresh()}>
          Refresh status
        </button>
      </div>

      {/* 1. Status line */}
      <section className="panel status-banner" aria-label="System status">
        <div className="status-line-content">
          <span className={`status-dot ${data.status_line.dot}`} aria-hidden="true" />
          <div>
            <p className="status-sentence">{data.status_line.text}</p>
            <p className="meta-line tabular">
              Active pilot limit: {data.status_line.won_clients} of {data.status_line.client_stop_limit}{" "}
              {data.profile?.tenant_id === "denialsdoctor" ? "signed clinics" : "signed clients"}
            </p>
          </div>
        </div>
        {data.profile?.status === "active" ? (
          <button
            type="button"
            className="btn-ghost"
            disabled={busyPause}
            onClick={() => void togglePause()}
          >
            {data.status_line.global_paused ? "Resume system" : "Pause outreach"}
          </button>
        ) : null}
      </section>

      {/* 2. Tonight's calls */}
      <section className="panel tonight-strip" aria-label="Tonight's calls">
        <div>
          <h2 className="panel-heading">Tonight's calls</h2>
          <div className="tonight-metrics">
            <span className="metric-big tabular">{data.tonight_calls.count}</span>
            <div>
              <p className="status-sentence">{data.tonight_calls.active_list_label}</p>
              <p className="meta-line tabular">
                Starts at {data.tonight_calls.first_call_time_ist} | Logged{" "}
                {data.tonight_calls.sprint20_logged} of {data.tonight_calls.sprint20_total}
                {data.tonight_calls.next_sprint_queued_count > 0
                  ? ` | ${data.tonight_calls.next_sprint_queued_count} ready in Next sprint`
                  : ""}
              </p>
            </div>
          </div>
        </div>
        <button
          type="button"
          className={data.tonight_calls.count > 0 && data.profile?.status !== "needs_business_info" ? "btn-primary" : "btn-ghost"}
          onClick={onStartCalling}
        >
          Start calling
        </button>
      </section>

      {/* 3. Needs you box */}
      <section className="panel" aria-label="Needs you">
        <h2 className="panel-heading">Needs you</h2>
        {data.needs_you.total_items === 0 ? (
          <p className="needs-empty">{data.needs_you.empty_message}</p>
        ) : (
          <ul className="row-list">
            {data.needs_you.items.map((item) => (
              <li key={item.type} className="row-list-item">
                <span>{item.label}</span>
                <button
                  type="button"
                  className="btn-ghost"
                  disabled={drillBusy}
                  onClick={() => void openDrilldownUrl(item.label, item.drilldown_url, item.signal_ids)}
                >
                  {item.action_label}
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* 4. Pipeline funnel (last 7 days) */}
      <section className="panel" aria-label="Pipeline funnel">
        <h2 className="panel-heading">Pipeline funnel (last {data.window_days} days)</h2>
        <div className="funnel-grid">
          {data.funnel.map((step) => (
            <div key={step.stage} className="funnel-cell">
              <button
                type="button"
                className="funnel-step-btn"
                onClick={() => void openDrilldownUrl(`${step.label} (${step.count})`, step.drilldown_url, step.signal_ids)}
              >
                <span className="funnel-num tabular">{step.count.toLocaleString()}</span>
                <span className="funnel-label">{step.label}</span>
              </button>
            </div>
          ))}
        </div>

        {(droppedAtGate?.why_breakdown?.length || excludedAfterClassify?.why_breakdown?.length) ? (
          <details className="why-disclosure">
            <summary className="why-summary">
              {droppedAtGate?.dropoff_label}
              {excludedAfterClassify?.dropoff_label ? ` · ${excludedAfterClassify.dropoff_label}` : ""}
            </summary>
            <ul className="row-list">
              {(droppedAtGate?.why_breakdown || []).map((w) => (
                <li key={`gate-${w.reason_code}`} className="row-list-item">
                  <span>{w.label}</span>
                  <button
                    type="button"
                    className="btn-ghost tabular"
                    onClick={() => void openDrilldownUrl(w.label, w.drilldown_url)}
                  >
                    View {w.count}
                  </button>
                </li>
              ))}
              {(excludedAfterClassify?.why_breakdown || []).map((w) => (
                <li key={`excl-${w.reason_code}`} className="row-list-item">
                  <span>Excluded later: {w.label}</span>
                  <button
                    type="button"
                    className="btn-ghost tabular"
                    onClick={() => void openDrilldownUrl(w.label, w.drilldown_url)}
                  >
                    View {w.count}
                  </button>
                </li>
              ))}
            </ul>
          </details>
        ) : null}
      </section>

      {/* 5. Channel cards */}
      <section className="panel" aria-label="Outreach channels">
        <h2 className="panel-heading">Outreach channels</h2>
        <div className="channel-grid">
          {data.channels.map((ch) => (
            <div key={ch.channel} className="channel-row">
              <div className="channel-head">
                <span className="channel-name">{ch.name}</span>
                <span className={badgeClass(ch.state)}>
                  <span className="state-dot-sm" aria-hidden="true" />
                  {pillLabel(ch.state)}
                </span>
              </div>
              <p className="meta-line">{ch.note}</p>
              {ch.channel === "email" ? (
                <div>
                  <button
                    type="button"
                    className="inline-link-btn"
                    onClick={() => setDrilldown({ title: "Manual email workflow", kind: "email_setup" })}
                  >
                    How manual email works
                  </button>
                </div>
              ) : null}
            </div>
          ))}
        </div>
      </section>

      {/* Evidence / Drilldown modal */}
      <dialog
        ref={dialogRef}
        className="console-dialog"
        aria-label={drilldown?.title || "Records"}
        onClose={() => setDrilldown(null)}
      >
        {drilldown ? (
          <div>
            <div className="page-header-row">
              <h2 className="panel-heading">{drilldown.title}</h2>
              <button type="button" className="btn-ghost" onClick={() => setDrilldown(null)}>
                Close
              </button>
            </div>
            {drilldown.kind === "email_setup" ? (
              <div className="row-list">
                <p>
                  This CRM is strictly manual-first. Employees send emails manually from their inbox and log every email, reply, and sentiment inside Workspace.
                </p>
                <p className="meta-line">
                  Automatic email sending remains permanently off until explicitly approved in a later phase.
                </p>
              </div>
            ) : drilldown.kind === "dead_letters" ? (
              <ul className="row-list">
                {drilldown.items.length === 0 ? (
                  <li className="row-list-item">No pending failed items.</li>
                ) : (
                  drilldown.items.map((dl) => (
                    <li key={dl.id} className="row-list-item">
                      <div>
                        <p className="status-sentence">{dl.label}</p>
                        <p className="meta-line">{dl.message}</p>
                      </div>
                      <div className="header-utils">
                        <button
                          type="button"
                          className="btn-ghost"
                          onClick={() => void handleDeadLetterAction(dl.id, "retry")}
                        >
                          Retry
                        </button>
                        <button
                          type="button"
                          className="btn-ghost"
                          onClick={() => void handleDeadLetterAction(dl.id, "resolve")}
                        >
                          Mark resolved
                        </button>
                      </div>
                    </li>
                  ))
                )}
              </ul>
            ) : (
              <>
                <div className="page-header-row wrap-mobile">
                  <p className="meta-line tabular">
                    Showing {drilldown.items.length} of {drilldown.total} matching records
                  </p>
                  {onNavigateUrl ? (
                    <button
                      type="button"
                      className="inline-link-btn"
                      onClick={() => {
                        const target = drilldown.drillUrl;
                        setDrilldown(null);
                        onNavigateUrl(target);
                      }}
                    >
                      Open full list in Leads
                    </button>
                  ) : null}
                </div>
                <ul className="row-list">
                  {drilldown.items.map((row) => (
                    <li key={row.signal_id} className="row-list-item">
                      <div>
                        <p className="status-sentence">
                          {row.organisation} {row.city || row.state ? `(${[row.city, row.state].filter(Boolean).join(", ")})` : ""}
                        </p>
                        <p className="meta-line">{row.why_lead || row.reason_label}</p>
                        <p className="meta-line">
                          {row.confidence_label} | {row.stage_label}
                        </p>
                      </div>
                      <div className="action-row-wrap">
                        {row.score ? <span className="tabular meta-line">Score {row.score}</span> : null}
                        {onNavigateUrl ? (
                          <button
                            type="button"
                            className="btn-ghost"
                            onClick={() => {
                              setDrilldown(null);
                              onNavigateUrl(`/leads/${encodeURIComponent(row.signal_id)}`);
                            }}
                          >
                            Open story
                          </button>
                        ) : null}
                      </div>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </div>
        ) : null}
      </dialog>
    </>
  );
}
