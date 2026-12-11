import { useEffect, useState } from "react";
import { api, type AuthUser, type DailyReportResponse, type QualityFlagItem } from "./api";

interface ReportsQualityScreenProps {
  currentUser: AuthUser | null;
  onToast: (msg: string) => void;
}

type ReportsTab = "daily" | "owner_combined" | "employees" | "quality";

export function ReportsQualityScreen({ currentUser, onToast }: ReportsQualityScreenProps) {
  const [tab, setTab] = useState<ReportsTab>("daily");
  const [daily, setDaily] = useState<DailyReportResponse | null>(null);
  const [combined, setCombined] = useState<DailyReportResponse | null>(null);
  const [flags, setFlags] = useState<QualityFlagItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);

  const canSeeCombined =
    currentUser?.role === "owner" &&
    (currentUser.allowed_tenants.includes("*") ||
      (currentUser.allowed_tenants.includes("denialsdoctor") && currentUser.allowed_tenants.includes("dharmasolutions")));

  async function refresh() {
    setLoading(true);
    try {
      const [rep, flg] = await Promise.all([api.getDailyReport(), api.listQualityFlags("all")]);
      setDaily(rep);
      setFlags(flg.items);
      if (canSeeCombined) {
        const comb = await api.getCombinedOwnerReport().catch(() => null);
        setCombined(comb);
      }
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not load reports.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refresh();
  }, []);

  async function handleRunAudit() {
    setBusy(true);
    try {
      const res = await api.runQualityAudit();
      onToast(`Quality audit completed (${res.new_flags_created} new flag(s) created).`);
      await refresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Audit failed.");
    } finally {
      setBusy(false);
    }
  }

  async function handleResolveFlag(id: number) {
    setBusy(true);
    try {
      await api.resolveQualityFlag(id, "Reviewed and resolved from CRM");
      onToast("Quality flag resolved.");
      await refresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not resolve flag.");
    } finally {
      setBusy(false);
    }
  }

  async function handleRequestDelivery(ch: "email" | "telegram") {
    try {
      await api.requestReportDelivery(ch);
      onToast(`External ${ch} report delivery queued for owner approval.`);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not request delivery.");
    }
  }

  if (loading && !daily) {
    return (
      <section className="panel loading-skeleton-shell" aria-live="polite">
        <h1 className="page-title">Daily reports & employee quality</h1>
        <p className="meta-line">Calculating funnel, activity counts, and quality checks...</p>
      </section>
    );
  }

  const m = daily?.metrics;
  const qm = daily?.quality_metrics || {};

  return (
    <>
      <div className="page-header-row wrap-mobile">
        <div className="page-title-stack">
          <h1 className="page-title">Reports & employee quality</h1>
          <p className="meta-line tabular">
            {daily?.business_name} | Report date: {daily?.report_date} | External Email/Telegram delivery disabled by default
          </p>
        </div>
        <div className="filter-tabs" role="tablist" aria-label="Report sections">
          <button type="button" role="tab" aria-selected={tab === "daily"} className="filter-tab" onClick={() => setTab("daily")}>
            Daily report
          </button>
          {canSeeCombined ? (
            <button type="button" role="tab" aria-selected={tab === "owner_combined"} className="filter-tab" onClick={() => setTab("owner_combined")}>
              Combined owner report
            </button>
          ) : null}
          <button type="button" role="tab" aria-selected={tab === "employees"} className="filter-tab" onClick={() => setTab("employees")}>
            Employee activity
          </button>
          <button type="button" role="tab" aria-selected={tab === "quality"} className="filter-tab tabular" onClick={() => setTab("quality")}>
            Quality flags ({flags.filter((f) => f.status === "open").length})
          </button>
        </div>
      </div>

      {tab === "daily" && daily && m ? (
        <>
          <section className="panel" aria-label="Export and delivery">
            <div className="page-header-row wrap-mobile">
              <h2 className="panel-heading" style={{ marginBottom: 0 }}>Daily summary ({daily.business_name})</h2>
              <div className="action-row-wrap">
                <a href="/api/reports/daily/export.pdf" className="btn-primary">Export PDF</a>
                <a href="/api/reports/daily/export.csv" className="btn-ghost">Export CSV</a>
                <button type="button" className="btn-ghost" onClick={() => void handleRequestDelivery("email")}>
                  Request email report
                </button>
                <button type="button" className="btn-ghost" onClick={() => void handleRequestDelivery("telegram")}>
                  Request Telegram report
                </button>
              </div>
            </div>

            <div className="funnel-grid" style={{ marginTop: "16px" }}>
              <div className="funnel-step"><div className="funnel-count tabular">{m.raw_leads_found.toLocaleString()}</div><div className="funnel-label">Raw leads found</div></div>
              <div className="funnel-step"><div className="funnel-count tabular">{m.verified_leads_added.toLocaleString()}</div><div className="funnel-label">Verified leads</div></div>
              <div className="funnel-step"><div className="funnel-count tabular">{m.rejected_leads.toLocaleString()}</div><div className="funnel-label">Rejected leads</div></div>
              <div className="funnel-step"><div className="funnel-count tabular">{m.emails_manually_sent}</div><div className="funnel-label">Manual emails sent</div></div>
              <div className="funnel-step"><div className="funnel-count tabular">{m.email_replies} / {m.positive_email_replies}</div><div className="funnel-label">Email replies / positive</div></div>
              <div className="funnel-step"><div className="funnel-count tabular">{m.calls_attempted} / {m.calls_connected}</div><div className="funnel-label">Calls attempted / connected</div></div>
              <div className="funnel-step"><div className="funnel-count tabular">{m.decision_makers_reached} / {m.interested_call_outcomes}</div><div className="funnel-label">DM reached / interested</div></div>
              <div className="funnel-step"><div className="funnel-count tabular">{m.social_touches} / {m.social_replies}</div><div className="funnel-label">Social touches / replies</div></div>
              <div className="funnel-step"><div className="funnel-count tabular">{m.opportunities_created}</div><div className="funnel-label">Opportunities created</div></div>
              <div className="funnel-step"><div className="funnel-count tabular">{m.qualified_leads_handed_to_owner}</div><div className="funnel-label">Handed to owner</div></div>
            </div>
          </section>

          <div className="detail-grid-two">
            <section className="panel" aria-label="Quality conversion ratios">
              <h2 className="panel-heading">Conversion & quality ratios</h2>
              <ul className="kv-list">
                <li className="kv-row"><span className="kv-key">Verified / raw leads</span><span className="kv-val tabular">{qm.verified_over_raw_pct ?? 0}%</span></li>
                <li className="kv-row"><span className="kv-key">Reachable / verified leads</span><span className="kv-val tabular">{qm.reachable_over_verified_pct ?? 0}%</span></li>
                <li className="kv-row"><span className="kv-key">Replies / emails sent</span><span className="kv-val tabular">{qm.replies_over_emails_sent_pct ?? 0}%</span></li>
                <li className="kv-row"><span className="kv-key">Positives / replies</span><span className="kv-val tabular">{qm.positives_over_replies_pct ?? 0}%</span></li>
                <li className="kv-row"><span className="kv-key">Connects / calls attempted</span><span className="kv-val tabular">{qm.connects_over_calls_attempted_pct ?? 0}%</span></li>
                <li className="kv-row"><span className="kv-key">Interested / connects</span><span className="kv-val tabular">{qm.interested_over_connects_pct ?? 0}%</span></li>
                <li className="kv-row"><span className="kv-key">Opportunities / total touches</span><span className="kv-val tabular">{qm.opportunities_over_total_touches_pct ?? 0}%</span></li>
              </ul>
            </section>

            <section className="panel" aria-label="Top rejections and tomorrow plan">
              <h2 className="panel-heading">Tomorrow's plan & top rejection reasons</h2>
              <p className="plan-summary" style={{ marginBottom: "12px" }}>{daily.tomorrow_plan}</p>
              <ul className="kv-list">
                {(m.top_rejection_reasons || []).map((r) => (
                  <li key={r.code} className="kv-row compact-key">
                    <span className="kv-key tabular">{r.count.toLocaleString()}</span>
                    <span className="kv-val">{r.label}</span>
                  </li>
                ))}
              </ul>
            </section>
          </div>
        </>
      ) : null}

      {tab === "owner_combined" && combined ? (
        <section className="panel" aria-label="Combined owner report">
          <h2 className="panel-heading">Combined owner report (DenialsDoctor + Dharma Solutions)</h2>
          <p className="meta-line" style={{ marginBottom: "14px" }}>{combined.tomorrow_plan}</p>
          <div className="funnel-grid">
            <div className="funnel-step"><div className="funnel-count tabular">{combined.metrics.raw_leads_found.toLocaleString()}</div><div className="funnel-label">Total raw leads</div></div>
            <div className="funnel-step"><div className="funnel-count tabular">{combined.metrics.verified_leads_added.toLocaleString()}</div><div className="funnel-label">Total verified</div></div>
            <div className="funnel-step"><div className="funnel-count tabular">{combined.metrics.total_manual_touches}</div><div className="funnel-label">Total manual touches</div></div>
            <div className="funnel-step"><div className="funnel-count tabular">{combined.metrics.opportunities_created}</div><div className="funnel-label">Total opportunities</div></div>
          </div>
          {(combined.profiles || []).length > 0 ? (
            <ul className="row-list" style={{ marginTop: "16px" }}>
              {combined.profiles!.map((p) => (
                <li key={p.tenant_id} className="row-list-item">
                  <div className="lead-row-main">
                    <p className="status-sentence">{p.business_name} ({p.profile_status === "active" ? "Active manual CRM" : "Needs business information"})</p>
                    <p className="meta-line tabular">
                      Verified leads: {p.metrics.verified_leads_added} | Emails: {p.metrics.emails_manually_sent} | Calls: {p.metrics.calls_attempted} | Social: {p.metrics.social_touches} | Opportunities: {p.metrics.opportunities_created}
                    </p>
                  </div>
                </li>
              ))}
            </ul>
          ) : null}
        </section>
      ) : null}

      {tab === "employees" && daily ? (
        <section className="panel" aria-label="Employee activity">
          <h2 className="panel-heading">Employee manual activity ({daily.business_name})</h2>
          {(daily.employee_activity || []).length === 0 ? (
            <p className="meta-line">No employee outreach logged for this profile yet.</p>
          ) : (
            <ul className="row-list">
              {daily.employee_activity!.map((emp) => (
                <li key={emp.employee} className="row-list-item">
                  <div className="lead-row-main">
                    <p className="status-sentence">{emp.employee}</p>
                    <p className="meta-line tabular">
                      Emails: {emp.emails} | Calls: {emp.calls} | Social: {emp.social} | Open quality flags: {emp.quality_flags}
                    </p>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      ) : null}

      {tab === "quality" ? (
        <section className="panel" aria-label="Employee quality checks">
          <div className="page-header-row wrap-mobile" style={{ marginBottom: "14px" }}>
            <h2 className="panel-heading" style={{ marginBottom: 0 }}>Employee quality flags ({flags.length})</h2>
            <button type="button" className="btn-primary" disabled={busy} onClick={() => void handleRunAudit()}>
              {busy ? "Auditing..." : "Run quality audit now"}
            </button>
          </div>
          {flags.length === 0 ? (
            <p className="needs-empty">Zero quality flags raised for {daily?.business_name}.</p>
          ) : (
            <ul className="row-list">
              {flags.map((flg) => (
                <li key={flg.id} className="row-list-item">
                  <div className="lead-row-main">
                    <p className="status-sentence">
                      {flg.flag_code.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase())} ({flg.severity})
                    </p>
                    <p className="meta-line">
                      Employee: {flg.employee_name || "Unknown"} | {flg.description}
                    </p>
                  </div>
                  <div className="lead-row-actions">
                    <span className={`state-badge ${flg.status === "resolved" ? "ok" : "warn"}`}>
                      <span className="state-dot-sm" aria-hidden="true" />
                      {flg.status}
                    </span>
                    {flg.status === "open" ? (
                      <button type="button" className="btn-ghost" disabled={busy} onClick={() => void handleResolveFlag(flg.id)}>
                        Mark resolved
                      </button>
                    ) : null}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      ) : null}
    </>
  );
}
