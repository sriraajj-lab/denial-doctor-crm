import { useEffect, useState, type FormEvent } from "react";
import { api, type LeadDetailResponse } from "./api";

interface LeadDetailScreenProps {
  signalId: string;
  onBack: () => void;
  onToast: (msg: string) => void;
}

function formatUsPhone(raw: string): string {
  const digits = raw.replace(/\D/g, "");
  if (digits.length === 10) {
    return `(${digits.slice(0, 3)}) ${digits.slice(3, 6)}-${digits.slice(6)}`;
  }
  return raw;
}

export function LeadDetailScreen({ signalId, onBack, onToast }: LeadDetailScreenProps) {
  const [data, setData] = useState<LeadDetailResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [noteText, setNoteText] = useState("");
  const [cbLocal, setCbLocal] = useState("");
  const [excludeReason, setExcludeReason] = useState("manual_excluded");
  const [busy, setBusy] = useState(false);
  const [editEnrichOpen, setEditEnrichOpen] = useState(false);
  const [enrPhone, setEnrPhone] = useState("");
  const [enrEmail, setEnrEmail] = useState("");
  const [enrWebsite, setEnrWebsite] = useState("");
  const [enrEmp, setEnrEmp] = useState("");
  const [enrSize, setEnrSize] = useState("");
  const [enrNotes, setEnrNotes] = useState("");

  async function refresh() {
    setLoading(true);
    setError("");
    try {
      const res = await api.getLeadDetail(signalId);
      setData(res);
      if (res.crm_fields) {
        setEnrPhone(res.crm_fields.phone || "");
        setEnrEmail(res.crm_fields.email || "");
        setEnrWebsite(res.crm_fields.website || "");
        setEnrEmp(res.crm_fields.assigned_employee || "");
        setEnrSize(res.crm_fields.company_size || "");
        setEnrNotes(res.crm_fields.lead_notes || "");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load lead story.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refresh();
    const tomorrow = new Date(Date.now() + 86400_000).toISOString().slice(0, 10);
    setCbLocal(`${tomorrow}T10:00`);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [signalId]);

  async function runAction(
    action: "add_note" | "schedule_callback" | "mark_won" | "mark_lost" | "suppress" | "exclude"
  ) {
    setBusy(true);
    try {
      const res = await api.actOnLead(signalId, {
        action,
        note: noteText.trim(),
        reason: excludeReason,
        callback_due_utc: action === "schedule_callback" && cbLocal ? new Date(cbLocal).toISOString() : undefined,
      });
      setNoteText("");
      if (res.stop_controller_triggered) {
        onToast("Marked won. Pilot client cap reached and outreach paused automatically.");
      } else {
        onToast("Saved update to lead timeline.");
      }
      await refresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not save lead update.");
    } finally {
      setBusy(false);
    }
  }

  function handleNoteSubmit(e: FormEvent) {
    e.preventDefault();
    if (!noteText.trim()) {
      onToast("Write a short note first.");
      return;
    }
    void runAction("add_note");
  }

  async function handleSaveEnrichment(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    try {
      await api.patchLeadCrm(signalId, {
        phone: enrPhone,
        email: enrEmail,
        website: enrWebsite,
        assigned_employee: enrEmp,
        company_size: enrSize,
        lead_notes: enrNotes,
      });
      setEditEnrichOpen(false);
      onToast("Saved enrichment and employee assignment.");
      await refresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not update enrichment.");
    } finally {
      setBusy(false);
    }
  }

  if (loading && !data) {
    return (
      <section className="panel loading-skeleton-shell" aria-live="polite">
        <button type="button" className="btn-ghost" onClick={onBack}>
          Back to leads
        </button>
        <h1 className="page-title">Lead story</h1>
        <p className="meta-line">Loading practice evidence...</p>
      </section>
    );
  }

  if (error || !data) {
    return (
      <section className="panel" role="alert">
        <button type="button" className="btn-ghost" onClick={onBack}>
          Back to leads
        </button>
        <h1 className="page-title">Lead story</h1>
        <p className="status-sentence">{error || "Lead not found."}</p>
      </section>
    );
  }

  const h = data.header;
  const sig = data.signal_card;
  const ver = data.verification;
  const statusClass = h.call_status === "open_now" ? "state-badge ok" : h.call_status === "opens_at" ? "state-badge warn" : "state-badge danger";

  return (
    <>
      <div className="page-header-row wrap-mobile">
        <button type="button" className="btn-ghost" onClick={onBack}>
          Back to leads
        </button>
        <button type="button" className="btn-ghost" onClick={() => void refresh()}>
          Refresh
        </button>
      </div>

      {/* Header card */}
      <section className="panel" aria-label="Practice overview">
        <div className="page-header-row wrap-mobile">
          <div>
            <h1 className="page-title">{h.organisation}</h1>
            <p className="meta-line tabular">
              {h.specialty} | {[h.city, h.state].filter(Boolean).join(", ")} | Local time: {h.local_time_now}
            </p>
            <p className="meta-line tabular">
              {ver.confidence_label} | Stage: {h.stage_label || h.stage} | Score: {data.scoring.score} ({data.scoring.band})
            </p>
          </div>
          <span className={`${statusClass} tabular`}>
            <span className="state-dot-sm" aria-hidden="true" />
            {h.call_status_badge}
          </span>
        </div>

        <div className="call-card-phone-row">
          {h.phone ? (
            <a href={`tel:${h.phone}`} className="phone-tel-link tabular">
              {formatUsPhone(h.phone)}
            </a>
          ) : (
            <span className="status-sentence">No phone number on file</span>
          )}
          {h.website ? (
            <a href={h.website} target="_blank" rel="noopener noreferrer" className="btn-ghost">
              Open practice website
            </a>
          ) : null}
          {h.npi_link ? (
            <a href={h.npi_link} target="_blank" rel="noopener noreferrer" className="btn-ghost">
              View Medicare registry
            </a>
          ) : null}
        </div>
      </section>

      <div className="detail-grid-two">
        {/* Why we think they need billing help + Score explanation */}
        <section className="panel" aria-label="Buying signal and score">
          <h2 className="panel-heading">Why they look ready for help</h2>
          <p className="meta-line tabular">
            {sig.signal_strength_label || sig.signal_type_label} | {sig.job_title || "Billing role"} | Posted {sig.signal_date}
          </p>
          {sig.quote ? <blockquote className="quote-box">"{sig.quote}"</blockquote> : null}
          {sig.source_url ? (
            <p>
              <a href={sig.source_url} target="_blank" rel="noopener noreferrer" className="inline-link-btn">
                Open original job or signal post
              </a>
            </p>
          ) : null}
          {sig.description_excerpt ? (
            <details className="why-disclosure">
              <summary className="why-summary">Read stored posting excerpt</summary>
              <p className="meta-line">{sig.description_excerpt}</p>
            </details>
          ) : null}

          <div className="script-block">
            <h3 className="script-title tabular">Why it scored {data.scoring.score}</h3>
            {data.scoring.reasons.length === 0 ? (
              <p className="meta-line">Score breakdown not recorded yet.</p>
            ) : (
              <ul className="kv-list">
                {data.scoring.reasons.map((rs, i) => {
                  const m = rs.match(/^([+-]?\d+)\s+(.+)$/);
                  return (
                    <li key={`${rs}-${i}`} className="kv-row compact-key">
                      {m ? (
                        <>
                          <span className="kv-key tabular">{m[1]}</span>
                          <span className="kv-val">{m[2]}</span>
                        </>
                      ) : (
                        <span className="kv-val">{rs}</span>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </section>

        {/* Verification checklist */}
        <section className="panel" aria-label="Practice verification checklist">
          <h2 className="panel-heading">How we verified this practice</h2>
          <div style={{ marginBottom: "10px" }}>
            <button type="button" className="btn-ghost" onClick={() => setEditEnrichOpen((v) => !v)}>
              {editEnrichOpen ? "Close enrichment editor" : "Edit enrichment & assignee"}
            </button>
          </div>
          {editEnrichOpen ? (
            <form onSubmit={(e) => void handleSaveEnrichment(e)} style={{ marginBottom: "14px" }}>
              <div className="settings-grid">
                <div className="field-group"><label htmlFor="ld-enr-ph" className="field-label">Phone</label><input id="ld-enr-ph" type="text" className="field-input" value={enrPhone} onChange={(e) => setEnrPhone(e.target.value)} /></div>
                <div className="field-group"><label htmlFor="ld-enr-em" className="field-label">Public email</label><input id="ld-enr-em" type="email" className="field-input" value={enrEmail} onChange={(e) => setEnrEmail(e.target.value)} /></div>
                <div className="field-group"><label htmlFor="ld-enr-web" className="field-label">Website</label><input id="ld-enr-web" type="url" className="field-input" value={enrWebsite} onChange={(e) => setEnrWebsite(e.target.value)} /></div>
                <div className="field-group"><label htmlFor="ld-enr-emp" className="field-label">Assigned employee</label><input id="ld-enr-emp" type="text" className="field-input" value={enrEmp} onChange={(e) => setEnrEmp(e.target.value)} /></div>
                <div className="field-group"><label htmlFor="ld-enr-sz" className="field-label">Company size</label><input id="ld-enr-sz" type="text" className="field-input" value={enrSize} onChange={(e) => setEnrSize(e.target.value)} /></div>
                <div className="field-group"><label htmlFor="ld-enr-nt" className="field-label">Notes</label><input id="ld-enr-nt" type="text" className="field-input" value={enrNotes} onChange={(e) => setEnrNotes(e.target.value)} /></div>
              </div>
              <div style={{ marginTop: "8px" }}><button type="submit" className="btn-primary" disabled={busy}>Save enrichment</button></div>
            </form>
          ) : null}
          <ul className="kv-list">
            <li className="kv-row">
              <span className="kv-key">Verification verdict</span>
              <span className="kv-val">{ver.reason_label}</span>
            </li>
            <li className="kv-row">
              <span className="kv-key">Medicare directory match</span>
              <span className="kv-val">
                {ver.npi_match.matched
                  ? `${ver.npi_match.org_name} (${ver.npi_match.city}, ${ver.npi_match.state}) | ${ver.npi_match.taxonomy || "Medical practice"}`
                  : "No public directory match yet"}
              </span>
            </li>
            <li className="kv-row">
              <span className="kv-key">Practice website</span>
              <span className="kv-val">{ver.website_match.matched ? ver.website_match.url : "No confirmed website"}</span>
            </li>
            <li className="kv-row">
              <span className="kv-key">Size & specialty check</span>
              <span className="kv-val">{ver.size_check.notes}</span>
            </li>
            <li className="kv-row">
              <span className="kv-key">Email status</span>
              <span className="kv-val">{ver.email_status.verdict_label}</span>
            </li>
            {data.crm_fields ? (
              <>
                <li className="kv-row">
                  <span className="kv-key">Enrichment & contactability</span>
                  <span className="kv-val tabular">
                    {data.crm_fields.enrichment_status.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase())} | Contactability: {data.crm_fields.contactability_score}/100 | Confidence: {(data.crm_fields.confidence_level || "medium").replace(/^\w/, (c) => c.toUpperCase())}
                  </span>
                </li>
                <li className="kv-row">
                  <span className="kv-key">Assigned employee</span>
                  <span className="kv-val">{data.crm_fields.assigned_employee || "Unassigned"}</span>
                </li>
                <li className="kv-row">
                  <span className="kv-key">Company size & location</span>
                  <span className="kv-val">
                    {data.crm_fields.company_size || "Not recorded"} | Location confidence: {data.crm_fields.location_confidence || "medium"}
                  </span>
                </li>
              </>
            ) : null}
            {ver.email_status.contact_name || ver.email_status.contact_title ? (
              <li className="kv-row">
                <span className="kv-key">Contact identified</span>
                <span className="kv-val">
                  {[ver.email_status.contact_name, ver.email_status.contact_title].filter(Boolean).join(" | ")}
                </span>
              </li>
            ) : null}
          </ul>

          <details className="why-disclosure">
            <summary className="why-summary">Technical details (for debugging)</summary>
            <ul className="kv-list">
              <li className="kv-row">
                <span className="kv-key">Eligibility tier & code</span>
                <span className="kv-val tabular">
                  {ver.technical_detail.tier} | {ver.technical_detail.reason_code || "none"}
                </span>
              </li>
              <li className="kv-row">
                <span className="kv-key">Registry number</span>
                <span className="kv-val tabular">{ver.technical_detail.npi || "none"}</span>
              </li>
              <li className="kv-row">
                <span className="kv-key">Email verdict code</span>
                <span className="kv-val">{ver.technical_detail.email_verdict || "unknown"}</span>
              </li>
              {ver.technical_detail.enterprise_markers ? (
                <li className="kv-row">
                  <span className="kv-key">Site flags</span>
                  <span className="kv-val">{ver.technical_detail.enterprise_markers}</span>
                </li>
              ) : null}
            </ul>
          </details>
        </section>
      </div>

      {/* Draft preview */}
      <section className="panel" aria-label="Outreach scripts preview">
        <h2 className="panel-heading">Outreach opener & preview (draft only)</h2>
        <div className="detail-grid-two">
          <div>
            <h3 className="script-title">Phone script (Angle {data.draft_preview.angle})</h3>
            <p>{data.draft_preview.phone_opener || "No phone draft available."}</p>
          </div>
          <div>
            <h3 className="script-title">Email preview (not sent during phone sprint)</h3>
            <p className="preline-copy" style={{ margin: 0 }}>{data.draft_preview.email_preview || "No email preview generated."}</p>
          </div>
        </div>
      </section>

      {/* Actions + Timeline */}
      <div className="detail-grid-two">
        <section className="panel" aria-label="Lead actions">
          <h2 className="panel-heading">Take action</h2>
          <form onSubmit={handleNoteSubmit}>
            <div className="field-group">
              <label htmlFor="lead-note-input" className="field-label">
                Add call or research note
              </label>
              <textarea
                id="lead-note-input"
                rows={3}
                className="field-textarea"
                placeholder="Write a note, callback request, or reason for closing"
                value={noteText}
                onChange={(e) => setNoteText(e.target.value)}
              />
            </div>
            <div className="action-row-wrap">
              <button type="submit" className="btn-primary" disabled={busy}>
                Save note
              </button>
              <button type="button" className="btn-ghost" disabled={busy} onClick={() => void runAction("mark_won")}>
                Mark won
              </button>
              <button type="button" className="btn-ghost" disabled={busy} onClick={() => void runAction("mark_lost")}>
                Mark not interested
              </button>
            </div>
          </form>

          <div className="script-block">
            <div className="field-group">
              <label htmlFor="lead-cb-dt" className="field-label">
                Schedule callback date & time
              </label>
              <input
                id="lead-cb-dt"
                type="datetime-local"
                className="field-input"
                value={cbLocal}
                onChange={(e) => setCbLocal(e.target.value)}
              />
            </div>
            <button type="button" className="btn-ghost" disabled={busy} onClick={() => void runAction("schedule_callback")}>
              Schedule callback
            </button>
          </div>

          <div className="script-block">
            <div className="field-group">
              <label htmlFor="lead-excl-reason" className="field-label">
                Exclude or permanently suppress practice
              </label>
              <select
                id="lead-excl-reason"
                className="field-input"
                value={excludeReason}
                onChange={(e) => setExcludeReason(e.target.value)}
              >
                <option value="manual_excluded">Wrong fit for this pilot</option>
                <option value="specialty_mismatch">Wrong medical specialty</option>
                <option value="enterprise_size_gt_15_locations">Practice too large (over 15 locations)</option>
                <option value="mso_affiliated">Uses outside corporate billing group</option>
                <option value="manual_suppressed">Asked never to be contacted again</option>
              </select>
            </div>
            <div className="action-row-wrap">
              <button type="button" className="btn-ghost" disabled={busy} onClick={() => void runAction("exclude")}>
                Exclude pool-wide
              </button>
              <button type="button" className="btn-ghost" disabled={busy} onClick={() => void runAction("suppress")}>
                Suppress permanently
              </button>
            </div>
          </div>
        </section>

        <section className="panel" aria-label="Lead timeline">
          <h2 className="panel-heading">Timeline & logged outreach ({data.timeline.length})</h2>
          {data.activity_logs && (data.activity_logs.emails.length > 0 || data.activity_logs.calls.length > 0 || data.activity_logs.social.length > 0) ? (
            <p className="meta-line tabular" style={{ marginBottom: "10px" }}>
              Manual touches logged: {data.activity_logs.emails.length} email(s), {data.activity_logs.calls.length} call(s), {data.activity_logs.social.length} social touch(es)
            </p>
          ) : null}
          {data.timeline.length === 0 ? (
            <p className="meta-line">No timeline events logged yet.</p>
          ) : (
            <ul className="row-list">
              {data.timeline.map((ev) => (
                <li key={ev.id} className="row-list-item">
                  <div>
                    <p className="status-sentence">{ev.summary}</p>
                    <p className="meta-line tabular">
                      {ev.event_at ? new Date(ev.event_at).toLocaleString() : "Timestamp pending"} |{" "}
                      {ev.event_type.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase())}
                    </p>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>
    </>
  );
}
