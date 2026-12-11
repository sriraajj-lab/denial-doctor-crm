import { useEffect, useState, type FormEvent } from "react";
import { api, type ApprovalItem, type AuthUser, type HostingStatusResponse, type SettingsResponse } from "./api";

interface SettingsScreenProps {
  currentUser: AuthUser | null;
  onNavigateUrl: (path: string) => void;
  onToast: (msg: string) => void;
}

const SPECIALTY_NAMES: Record<string, string> = {
  obgyn: "OB-GYN & Women's Health",
  internal_medicine: "Internal Medicine",
  pain_management: "Pain Management",
};

export function SettingsScreen({ currentUser, onNavigateUrl, onToast }: SettingsScreenProps) {
  const [tab, setTab] = useState<"limits" | "approvals" | "hosting" | "team">("limits");
  const [data, setData] = useState<SettingsResponse | null>(null);
  const [approvals, setApprovals] = useState<ApprovalItem[]>([]);
  const [hosting, setHosting] = useState<HostingStatusResponse | null>(null);
  const [teamUsers, setTeamUsers] = useState<AuthUser[]>([]);
  const [newEmpEmail, setNewEmpEmail] = useState("");
  const [newEmpName, setNewEmpName] = useState("");
  const [newEmpPw, setNewEmpPw] = useState("");
  const [newEmpRole, setNewEmpRole] = useState<"employee" | "manager" | "owner">("employee");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);
  const [testingAlert, setTestingAlert] = useState(false);

  const [adzunaCap, setAdzunaCap] = useState(26);
  const [jobspyCap, setJobspyCap] = useState(208);
  const [callListCap, setCallListCap] = useState(15);
  const [cooldownDays, setCooldownDays] = useState(14);
  const [clientStopLimit, setClientStopLimit] = useState(2);
  const [dailyListActive, setDailyListActive] = useState(false);
  const [digestEnabled, setDigestEnabled] = useState(false);
  const [quietStart, setQuietStart] = useState("08:30");
  const [quietEnd, setQuietEnd] = useState("17:00");
  const [excludedText, setExcludedText] = useState("");

  function syncForm(res: SettingsResponse) {
    setAdzunaCap(res.daily_caps.adzuna_daily_call_cap);
    setJobspyCap(res.daily_caps.jobspy_daily_query_cap);
    setCallListCap(res.daily_caps.call_list_daily_cap);
    setCooldownDays(res.daily_caps.call_cooldown_days);
    setClientStopLimit(res.client_stop_limit);
    setDailyListActive(res.call_list_mode.daily_list_active);
    setDigestEnabled(res.alerts.morning_digest_enabled);
    setQuietStart(res.quiet_hours.local_start || "08:30");
    setQuietEnd(res.quiet_hours.local_end || "17:00");
    setExcludedText((res.excluded_organisations || []).join("\n"));
  }

  async function refresh() {
    setLoading(true);
    setError("");
    try {
      const [res, appr, hst] = await Promise.all([
        api.getSettings(),
        api.listApprovals(),
        api.getHostingStatus(),
      ]);
      setData(res);
      setApprovals(appr.items);
      setHosting(hst);
      syncForm(res);
      if (currentUser && (currentUser.role === "owner" || currentUser.role === "manager")) {
        const uRes = await api.listUsers().catch(() => ({ items: [] }));
        setTeamUsers(uRes.items);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load settings.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refresh();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function handleSave(e: FormEvent) {
    e.preventDefault();
    setSaving(true);
    try {
      const excluded = excludedText
        .split(/\r?\n/)
        .map((s) => s.trim())
        .filter(Boolean);
      const res = await api.updateSettings({
        adzuna_daily_call_cap: adzunaCap,
        jobspy_daily_query_cap: jobspyCap,
        call_list_daily_cap: callListCap,
        call_cooldown_days: cooldownDays,
        client_stop_limit: clientStopLimit,
        daily_list_active: dailyListActive,
        morning_digest_enabled: digestEnabled,
        quiet_hours: { local_start: quietStart, local_end: quietEnd },
        excluded_organisations: excluded,
      });
      setData(res);
      syncForm(res);
      onToast("Saved settings cleanly.");
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not save settings.");
    } finally {
      setSaving(false);
    }
  }

  async function handleTestAlert() {
    setTestingAlert(true);
    try {
      const res = await api.testAlertConnection();
      const anySent = res.results.some((r) => r.sent);
      if (anySent) {
        onToast("Sent test message to configured alert channel.");
      } else {
        const statuses = res.results.map((r) => `${r.channel}: ${r.status}`).join(", ");
        onToast(`Test alert checked (${statuses || "no alert channels set up in your local settings file"}).`);
      }
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Alert connection test failed.");
    } finally {
      setTestingAlert(false);
    }
  }

  async function handleDecideApproval(id: number, decision: "approved" | "rejected") {
    try {
      await api.decideApproval(id, decision);
      onToast(`Approval request ${decision}.`);
      await refresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not process approval.");
    }
  }

  async function handleCreateEmployee(e: FormEvent) {
    e.preventDefault();
    try {
      await api.createUser({ email: newEmpEmail, full_name: newEmpName, password: newEmpPw, role: newEmpRole });
      onToast("Created team user scoped cleanly to this profile.");
      setNewEmpEmail("");
      setNewEmpName("");
      setNewEmpPw("");
      await refresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not create user.");
    }
  }

  if (loading && !data) {
    return (
      <section className="panel loading-skeleton-shell" aria-live="polite">
        <h1 className="page-title">Settings</h1>
        <p className="meta-line">Loading operational limits and configuration...</p>
      </section>
    );
  }

  if (error || !data) {
    return (
      <section className="panel" role="alert">
        <h1 className="page-title">Settings</h1>
        <p className="status-sentence">{error || "Could not load settings."}</p>
        <button type="button" className="btn-primary" onClick={() => void refresh()}>
          Try again
        </button>
      </section>
    );
  }

  return (
    <>
      <div className="page-header-row wrap-mobile">
        <div className="page-title-stack">
          <h1 className="page-title">Settings, approvals & hosting</h1>
          <p className="meta-line">Manage profile caps, owner approvals, subdomain isolation, team accounts, and system health.</p>
        </div>
        <div className="action-row-wrap">
          <button type="button" className="btn-ghost" onClick={() => onNavigateUrl("/health")}>
            System health
          </button>
          {tab === "limits" ? (
            <button type="submit" form="console-settings-form" className="btn-primary" disabled={saving}>
              {saving ? "Saving settings..." : "Save settings"}
            </button>
          ) : null}
        </div>
      </div>

      <div className="filter-tabs" role="tablist" aria-label="Settings views">
        <button type="button" role="tab" aria-selected={tab === "limits"} className="filter-tab" onClick={() => setTab("limits")}>
          Operational settings
        </button>
        <button type="button" role="tab" aria-selected={tab === "approvals"} className="filter-tab tabular" onClick={() => setTab("approvals")}>
          Approvals ({approvals.filter((a) => a.status === "pending").length})
        </button>
        <button type="button" role="tab" aria-selected={tab === "hosting"} className="filter-tab" onClick={() => setTab("hosting")}>
          Hosting & DNS security
        </button>
        <button type="button" role="tab" aria-selected={tab === "team"} className="filter-tab tabular" onClick={() => setTab("team")}>
          Team accounts ({teamUsers.length})
        </button>
      </div>

      {tab === "approvals" ? (
        <section className="panel" aria-label="Owner approvals queue">
          <h2 className="panel-heading">Owner approvals required</h2>
          <p className="meta-line" style={{ marginBottom: "12px" }}>
            ICP updates, paid tools, lead deletions, profile settings, and external report deliveries wait here until an owner approves them.
          </p>
          {approvals.length === 0 ? (
            <p className="needs-empty">No approval requests queued.</p>
          ) : (
            <ul className="row-list">
              {approvals.map((ap) => (
                <li key={ap.id} className="row-list-item">
                  <div className="lead-row-main">
                    <p className="status-sentence">{ap.title} ({ap.request_type.replace(/_/g, " ")})</p>
                    <p className="meta-line">{ap.summary} | Requested by {ap.requested_by}</p>
                  </div>
                  <div className="lead-row-actions">
                    <span className={`state-badge ${ap.status === "approved" ? "ok" : ap.status === "rejected" ? "danger" : "warn"}`}>
                      <span className="state-dot-sm" aria-hidden="true" />
                      {ap.status}
                    </span>
                    {ap.status === "pending" && (currentUser?.role === "owner" || currentUser?.role === "manager") ? (
                      <>
                        <button type="button" className="btn-primary" onClick={() => void handleDecideApproval(ap.id, "approved")}>Approve</button>
                        <button type="button" className="btn-ghost" onClick={() => void handleDecideApproval(ap.id, "rejected")}>Reject</button>
                      </>
                    ) : null}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      ) : null}

      {tab === "hosting" && hosting ? (
        <section className="panel" aria-label="Subdomain hosting and DNS status">
          <h2 className="panel-heading">Hosting, subdomain isolation & DNS targets</h2>
          <ul className="kv-list">
            <li className="kv-row"><span className="kv-key">Active profile host</span><span className="kv-val">{hosting.bound_subdomain} ({hosting.active_profile})</span></li>
            <li className="kv-row"><span className="kv-key">Automation lock</span><span className="kv-val">Locked off (manual-first CRM: no automatic emails, calls, or social messages)</span></li>
            <li className="kv-row"><span className="kv-key">Security controls</span><span className="kv-val">HTTPS reverse proxy + Login required + HttpOnly cookie + CSRF + server-side host lock</span></li>
            <li className="kv-row"><span className="kv-key">Profile storage</span><span className="kv-val">{hosting.storage_isolation.documents_dir}</span></li>
            {hosting.dns_records_needed.map((d) => (
              <li key={d.host} className="kv-row">
                <span className="kv-key">Pending DNS · {d.type}</span>
                <span className="kv-val">{d.host} -&gt; {d.target} ({d.status})</span>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {tab === "team" ? (
        <>
          <form className="panel" onSubmit={(e) => void handleCreateEmployee(e)}>
            <h2 className="panel-heading">Add employee or manager account</h2>
            <div className="settings-grid">
              <div className="field-group"><label htmlFor="tu-name" className="field-label">Full name</label><input id="tu-name" type="text" required className="field-input" value={newEmpName} onChange={(e) => setNewEmpName(e.target.value)} /></div>
              <div className="field-group"><label htmlFor="tu-email" className="field-label">Email</label><input id="tu-email" type="email" required className="field-input" value={newEmpEmail} onChange={(e) => setNewEmpEmail(e.target.value)} /></div>
              <div className="field-group"><label htmlFor="tu-role" className="field-label">Role</label><select id="tu-role" className="field-input" value={newEmpRole} onChange={(e) => setNewEmpRole(e.target.value as "employee" | "manager" | "owner")}><option value="employee">Employee</option><option value="manager">Manager</option><option value="owner">Owner</option></select></div>
              <div className="field-group"><label htmlFor="tu-pw" className="field-label">Strong password (12+ chars)</label><input id="tu-pw" type="password" required minLength={12} className="field-input" value={newEmpPw} onChange={(e) => setNewEmpPw(e.target.value)} /></div>
            </div>
            <div style={{ marginTop: "12px" }}><button type="submit" className="btn-primary">Create user for this profile</button></div>
          </form>
          <section className="panel" aria-label="Team roster">
            <h2 className="panel-heading tabular">Users with access ({teamUsers.length})</h2>
            <ul className="row-list">
              {teamUsers.map((u) => (
                <li key={u.id} className="row-list-item">
                  <div>
                    <p className="status-sentence">{u.full_name} ({u.role})</p>
                    <p className="meta-line">{u.email} | Profiles: {u.allowed_tenants.join(", ")}</p>
                  </div>
                </li>
              ))}
            </ul>
          </section>
        </>
      ) : null}

      {tab === "limits" ? (
      <form id="console-settings-form" onSubmit={handleSave} className="main-container" style={{ padding: 0 }}>
        {/* Daily Caps & Quiet Hours */}
        <section className="panel" aria-label="Daily caps and calling windows">
          <h2 className="panel-heading">Daily limits and calling hours</h2>
          <div className="settings-grid">
            <div className="field-group">
              <label htmlFor="set-adzuna" className="field-label">
                Adzuna daily search call limit
              </label>
              <input
                id="set-adzuna"
                type="number"
                min={1}
                max={200}
                className="field-input tabular"
                value={adzunaCap}
                onChange={(e) => setAdzunaCap(Number(e.target.value) || 26)}
              />
            </div>

            <div className="field-group">
              <label htmlFor="set-jobspy" className="field-label">
                Job board daily search limit
              </label>
              <input
                id="set-jobspy"
                type="number"
                min={1}
                max={1000}
                className="field-input tabular"
                value={jobspyCap}
                onChange={(e) => setJobspyCap(Number(e.target.value) || 208)}
              />
            </div>

            <div className="field-group">
              <label htmlFor="set-callcap" className="field-label">
                Next sprint daily call list size
              </label>
              <input
                id="set-callcap"
                type="number"
                min={1}
                max={100}
                className="field-input tabular"
                value={callListCap}
                onChange={(e) => setCallListCap(Number(e.target.value) || 15)}
              />
            </div>

            <div className="field-group">
              <label htmlFor="set-cooldown" className="field-label">
                Days to wait before re-calling a clinic
              </label>
              <input
                id="set-cooldown"
                type="number"
                min={1}
                max={90}
                className="field-input tabular"
                value={cooldownDays}
                onChange={(e) => setCooldownDays(Number(e.target.value) || 14)}
              />
            </div>

            <div className="field-group">
              <label htmlFor="set-stoplimit" className="field-label">
                Auto-pause limit (won clinics)
              </label>
              <input
                id="set-stoplimit"
                type="number"
                min={1}
                max={50}
                className="field-input tabular"
                value={clientStopLimit}
                onChange={(e) => setClientStopLimit(Number(e.target.value) || 2)}
              />
            </div>

            <div className="field-group">
              <label htmlFor="set-qstart" className="field-label">
                Local clinic calling starts at
              </label>
              <input
                id="set-qstart"
                type="time"
                className="field-input tabular"
                value={quietStart}
                onChange={(e) => setQuietStart(e.target.value)}
              />
            </div>

            <div className="field-group">
              <label htmlFor="set-qend" className="field-label">
                Local clinic calling stops at
              </label>
              <input
                id="set-qend"
                type="time"
                className="field-input tabular"
                value={quietEnd}
                onChange={(e) => setQuietEnd(e.target.value)}
              />
            </div>
          </div>
        </section>

        {/* Call list mode & Alerts */}
        <section className="panel" aria-label="Call list mode and alerts">
          <h2 className="panel-heading">Call desk mode and alerts</h2>

          <label className="check-row">
            <input
              type="checkbox"
              className="check-box"
              checked={dailyListActive}
              onChange={(e) => setDailyListActive(e.target.checked)}
            />
            Switch Call desk to Next sprint now (leave unchecked to finish your frozen Sprint 20 list first)
          </label>

          <label className="check-row">
            <input
              type="checkbox"
              className="check-box"
              checked={digestEnabled}
              onChange={(e) => setDigestEnabled(e.target.checked)}
            />
            Send optional morning summary message (hot leads and system failures always alert immediately)
          </label>

          <p className="meta-line">
            Telegram alerts: {data.alerts.telegram_connected ? "Connected" : "Not configured yet (add bot token and chat ID in your local settings file)"} | Alert email:{" "}
            {data.alerts.alert_email_configured ? "Configured" : "Not configured"}
          </p>

          <div className="dialog-actions" style={{ justifyContent: "flex-start" }}>
            <button
              type="button"
              className="btn-ghost"
              disabled={testingAlert}
              onClick={() => void handleTestAlert()}
            >
              {testingAlert ? "Testing alert..." : "Send test alert"}
            </button>
          </div>
        </section>

        {/* Excluded organisations & Sender reference */}
        <div className="detail-grid-two">
          <section className="panel" aria-label="Excluded organisations">
            <h2 className="panel-heading">Always-excluded organisations</h2>
            <div className="field-group">
              <label htmlFor="set-excluded" className="field-label">
                One organisation name per line
              </label>
              <textarea
                id="set-excluded"
                rows={5}
                className="field-textarea"
                placeholder="Example Health System"
                value={excludedText}
                onChange={(e) => setExcludedText(e.target.value)}
              />
            </div>
          </section>

          <section className="panel" aria-label="Sender identity and targets">
            <h2 className="panel-heading">Sender identity and search targets (read-only)</h2>
            <ul className="kv-list">
              <li className="kv-row">
                <span className="kv-key">Sender name</span>
                <span className="kv-val">{data.sender_identity.sender_name || "Not set yet"}</span>
              </li>
              <li className="kv-row">
                <span className="kv-key">Mailing address</span>
                <span className="kv-val">{data.sender_identity.postal_address || "Not set yet"}</span>
              </li>
              <li className="kv-row">
                <span className="kv-key">Target specialties</span>
                <span className="kv-val">{data.specialties.map((s) => SPECIALTY_NAMES[s] || s).join(", ")}</span>
              </li>
              <li className="kv-row">
                <span className="kv-key">Active billing search roles</span>
                <span className="kv-val">{data.search_terms.role_terms.slice(0, 8).join(", ")}</span>
              </li>
            </ul>
          </section>
        </div>

        <div>
          <button type="submit" className="btn-primary" disabled={saving}>
            {saving ? "Saving settings..." : "Save settings"}
          </button>
        </div>
      </form>
      ) : null}
    </>
  );
}
