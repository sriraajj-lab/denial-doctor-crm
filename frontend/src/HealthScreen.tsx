import { useEffect, useState } from "react";
import { api, type HealthResponse } from "./api";

interface HealthScreenProps {
  onToast: (msg: string) => void;
}

function sourceBadgeClass(status: string): string {
  const s = status.toLowerCase();
  if (s === "ok" || s === "ready" || s === "on") return "state-badge ok";
  if (s === "failed" || s === "blocked") return "state-badge danger";
  return "state-badge warn";
}

function channelName(key: string): string {
  const map: Record<string, string> = {
    email: "Email",
    phone: "Phone calling",
    linkedin: "LinkedIn drafts",
    reddit: "Reddit signals",
    facebook: "Facebook",
    x: "X (Twitter)",
  };
  return map[key] || key;
}

const KEY_LABELS: Record<string, string> = {
  adzuna: "Adzuna job board search",
  model_llm: "AI classifier assistant",
  reddit_oauth: "Reddit community connection",
  verifier_api: "External email inbox checker",
  telegram: "Phone alerts (Telegram)",
  database: "Practice database",
  jina: "Web search fallback",
};

const SOURCE_LABELS: Record<string, string> = {
  adzuna: "Adzuna job board",
  jobspy: "Public job boards (Indeed)",
  reddit: "Reddit community posts",
  manual: "Manually added signals",
};

const JOB_LABELS: Record<string, string> = {
  health_check: "System health check",
  collect_signals: "Collect new signals",
  "collect:adzuna": "Collect Adzuna job board",
  "collect:jobspy": "Collect Public job boards (Indeed)",
  "collect:reddit": "Collect Reddit community",
  "collect:manual": "Import manual signals",
  process_pipeline: "Check and score leads",
  "stage1:gate": "Screen raw signals",
  "stage2:classify": "Classify billing need",
  "stage3:resolve": "Verify clinic identity",
  "stage4:contacts": "Check clinic websites",
  "stage5:verify": "Check email deliverability",
  "stage6:score": "Score leads",
  "stage7:select": "Build call list",
  "stage8:drafts": "Prepare outreach scripts",
  build_call_list: "Build next call list",
  morning_digest: "Morning summary",
  reply_reader: "Reply reader",
  weekly_learning_report: "Weekly learning report",
};

const STAGE_TASK_LABELS: Record<string, string> = {
  collect: "Collecting new signals",
  "stage1:collect": "Collecting new signals",
  gate: "Filtering clinic signals",
  "stage2:classify": "Classifying hiring pain",
  classify: "Classifying hiring pain",
  "stage3:resolve": "Verifying clinic identity",
  resolve: "Verifying clinic identity",
  "stage4:contacts": "Checking clinic websites for contacts",
  stage4_contacts: "Checking clinic websites for contacts",
  contacts: "Checking clinic websites for contacts",
  "stage5:verify": "Checking email deliverability",
  verify: "Checking email deliverability",
  score: "Scoring leads",
  select: "Building call sheet",
};

function formatStageTaskLabel(stage: string): string {
  const s = (stage || "").trim();
  if (!s) return "Background task";
  if (STAGE_TASK_LABELS[s]) return STAGE_TASK_LABELS[s];
  return s.replace(/^stage\d+[:_]/i, "").replace(/[_:]+/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

function channelStateLabel(state: string): string {
  const s = (state || "").trim().toLowerCase();
  if (s === "on" || s === "ok") return "Active";
  if (s === "blocked") return "Blocked";
  if (s === "approval_only") return "Approval only";
  if (s === "not_configured") return "Not set up";
  if (s === "not_connected") return "Not connected";
  return s.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());
}

export function HealthScreen({ onToast }: HealthScreenProps) {
  const [data, setData] = useState<HealthResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busyId, setBusyId] = useState<number | null>(null);
  const [busyPause, setBusyPause] = useState(false);

  async function refresh() {
    setLoading(true);
    setError("");
    try {
      const res = await api.getHealth();
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load system health.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refresh();
  }, []);

  async function handlePauseToggle() {
    if (!data) return;
    setBusyPause(true);
    try {
      if (data.guard_rails.global_paused) {
        await api.resumeSystem();
        onToast("Outreach system resumed.");
      } else {
        await api.pauseSystem("Paused manually from System health");
        onToast("Outreach paused safely.");
      }
      await refresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not change system state.");
    } finally {
      setBusyPause(false);
    }
  }

  async function handleDeadLetter(id: number, action: "retry" | "resolve") {
    setBusyId(id);
    try {
      if (action === "retry") {
        await api.retryDeadLetter(id);
        onToast("Retried failed task.");
      } else {
        await api.resolveDeadLetter(id);
        onToast("Marked failed item resolved.");
      }
      await refresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not update failed item.");
    } finally {
      setBusyId(null);
    }
  }

  if (loading && !data) {
    return (
      <section className="panel loading-skeleton-shell" aria-live="polite">
        <h1 className="page-title">System health</h1>
        <p className="meta-line">Checking database, background jobs, and source caps...</p>
      </section>
    );
  }

  if (error || !data) {
    return (
      <section className="panel" role="alert">
        <h1 className="page-title">System health</h1>
        <p className="status-sentence">{error || "Could not connect to health service."}</p>
        <button type="button" className="btn-primary" onClick={() => void refresh()}>
          Try again
        </button>
      </section>
    );
  }

  const dotClass = data.guard_rails.global_paused
    ? "amber"
    : data.status === "ok"
      ? "green"
      : "amber";

  return (
    <>
      <div className="page-header-row wrap-mobile">
        <div className="page-title-stack">
          <h1 className="page-title">System health</h1>
          <p className="meta-line tabular">
            Database leads: {data.database.total_leads ?? 0} | Disk free: {data.disk_free_gb} GB | Background scheduler:{" "}
            {data.scheduler_running ? "Running" : "Stopped"}
          </p>
        </div>
        <div className="action-row-wrap">
          <button type="button" className="btn-ghost" onClick={() => void refresh()}>
            Refresh
          </button>
          <button type="button" className="btn-ghost" disabled={busyPause} onClick={() => void handlePauseToggle()}>
            {data.guard_rails.global_paused ? "Resume system" : "Pause outreach"}
          </button>
        </div>
      </div>

      {/* Overall Guard Rails Summary */}
      <section className="panel status-banner" aria-label="Guard rails summary">
        <div className="status-line-content">
          <span className={`status-dot ${dotClass}`} aria-hidden="true" />
          <div>
            <p className="status-sentence">
              {data.guard_rails.global_paused
                ? `Outreach paused (${data.guard_rails.pause_reason || "Operator paused"})`
                : data.pending_dead_letters > 0
                  ? `${data.pending_dead_letters} failed item${data.pending_dead_letters === 1 ? "" : "s"} waiting for a look`
                  : "All guard rails healthy and running automatically."}
            </p>
            <p className="meta-line tabular">
              AI spend today: ${data.guard_rails.model_spend_today_usd.toFixed(2)} of ${data.guard_rails.model_daily_cap_usd.toFixed(2)} daily cap | Won clients:{" "}
              {data.guard_rails.won_clients} of {data.guard_rails.client_stop_limit}
            </p>
          </div>
        </div>
      </section>

      <div className="detail-grid-two">
        {/* Source daily quotas */}
        <section className="panel" aria-label="Signal sources and daily limits">
          <h2 className="panel-heading">Signal sources and daily caps</h2>
          <ul className="row-list">
            {data.sources.map((src) => {
              const hideDupMsg =
                !src.message ||
                src.message.trim().toLowerCase() === src.status_label.trim().toLowerCase();
              return (
                <li key={src.source} className="row-list-item">
                  <div className="lead-row-main">
                    <div className="channel-head">
                      <span className="channel-name">{SOURCE_LABELS[src.source] || src.source}</span>
                      <span className={sourceBadgeClass(src.status)}>
                        <span className="state-dot-sm" aria-hidden="true" />
                        {src.status_label}
                      </span>
                    </div>
                    <p className="meta-line tabular">
                      {src.calls_limit > 0
                        ? `Calls today: ${src.calls_used} of ${src.calls_limit}`
                        : `Calls logged today: ${src.calls_used}`}
                      {!hideDupMsg ? ` | ${src.message}` : ""}
                    </p>
                  </div>
                </li>
              );
            })}
          </ul>
        </section>

        {/* Credentials check (presence only) */}
        <section className="panel" aria-label="Connected services">
          <h2 className="panel-heading">Connected services</h2>
          <ul className="kv-list">
            {Object.entries(data.keys).map(([k, info]) => (
              <li key={k} className="kv-row">
                <span className="kv-key">{info.label || KEY_LABELS[k] || k.replace(/_/g, " ")}</span>
                <span className={info.configured ? "state-badge ok" : "state-badge warn"}>
                  <span className="state-dot-sm" aria-hidden="true" />
                  {info.configured ? "Connected" : "Not configured"}
                </span>
              </li>
            ))}
          </ul>
        </section>
      </div>

      {/* Outreach Channels */}
      <section className="panel" aria-label="Channel readiness">
        <h2 className="panel-heading">Channel safety status</h2>
        <div className="channel-grid">
          {Object.entries(data.channels).map(([ch, chInfo]) => (
            <div key={ch} className="channel-row">
              <div className="channel-head">
                <span className="channel-name">{channelName(ch)}</span>
                <span className={sourceBadgeClass(chInfo.state)}>
                  <span className="state-dot-sm" aria-hidden="true" />
                  {channelStateLabel(chInfo.state)}
                </span>
              </div>
              <p className="meta-line tabular">{chInfo.reason}</p>
            </div>
          ))}
        </div>
      </section>

      {/* Pending Dead Letters */}
      <section className="panel" aria-label="Failed items needing attention">
        <h2 className="panel-heading tabular">Failed items needing attention ({data.pending_dead_letters})</h2>
        {data.dead_letters.length === 0 ? (
          <p className="needs-empty">No pending failed items. Interrupted restarts resume automatically.</p>
        ) : (
          <ul className="row-list">
            {data.dead_letters.map((dl) => (
              <li key={dl.id} className="row-list-item">
                <div className="lead-row-main">
                  <p className="status-sentence">{dl.label}</p>
                  <p className="meta-line">
                    Task: {formatStageTaskLabel(dl.stage)} | Source: {SOURCE_LABELS[dl.source] || dl.source.replace(/_/g, " ")} | Retries: {dl.retry_count}
                  </p>
                  <p className="meta-line">{dl.message}</p>
                </div>
                <div className="action-row-wrap">
                  <button
                    type="button"
                    className="btn-ghost"
                    disabled={busyId === dl.id}
                    onClick={() => void handleDeadLetter(dl.id, "retry")}
                  >
                    Retry
                  </button>
                  <button
                    type="button"
                    className="btn-ghost"
                    disabled={busyId === dl.id}
                    onClick={() => void handleDeadLetter(dl.id, "resolve")}
                  >
                    Mark resolved
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* Recent workflow runs distinguishing interrupted auto-resumes from real failures */}
      <section className="panel" aria-label="Recent background jobs">
        <h2 className="panel-heading">Scheduled jobs & recent activity</h2>
        {data.scheduled_jobs.length > 0 ? (
          <ul className="kv-list">
            {data.scheduled_jobs.map((sj) => (
              <li key={sj.id} className="kv-row">
                <span className="kv-key">
                  {JOB_LABELS[sj.id] || sj.id.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase())}
                </span>
                <span className="kv-val tabular">
                  Next run: {sj.next_run_ist ? new Date(sj.next_run_ist).toLocaleString() : "On demand"}
                </span>
              </li>
            ))}
          </ul>
        ) : null}

        <details className="why-disclosure" open>
          <summary className="why-summary">Last 20 background runs</summary>
          <ul className="row-list">
            {data.recent_workflow_runs.map((r) => (
              <li key={r.id} className="row-list-item">
                <div className="lead-row-main">
                  <p className="status-sentence">
                    {r.job_label || JOB_LABELS[r.job_name] || formatStageTaskLabel(r.job_name)} (
                    {r.trigger_label || r.trigger_type.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase())})
                  </p>
                  <p className="meta-line tabular">
                    {r.started_at ? new Date(r.started_at).toLocaleString() : ""} | Processed {r.input_count} rows,{" "}
                    {r.success_count} succeeded{r.duration_label ? ` (${r.duration_label})` : ""}
                    {r.error_message ? ` | Note: ${r.error_message}` : ""}
                  </p>
                </div>
                <span className={sourceBadgeClass(r.status === "interrupted" ? "warn" : r.status)}>
                  <span className="state-dot-sm" aria-hidden="true" />
                  {r.status_label}
                </span>
              </li>
            ))}
          </ul>
        </details>
      </section>
    </>
  );
}
