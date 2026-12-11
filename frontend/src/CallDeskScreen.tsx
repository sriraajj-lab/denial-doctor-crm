import { useEffect, useMemo, useRef, useState } from "react";
import { api, type CallCard, type CallsResponse } from "./api";

interface CallDeskScreenProps {
  onOpenLead?: (signalId: string) => void;
  onToast: (msg: string) => void;
}

type ModalMode =
  | { kind: "callback"; card: CallCard }
  | { kind: "positive"; card: CallCard; outcome: "interested" | "meeting_booked" }
  | null;

function formatUsPhone(raw: string): string {
  const digits = raw.replace(/\D/g, "");
  if (digits.length === 10) {
    return `(${digits.slice(0, 3)}) ${digits.slice(3, 6)}-${digits.slice(6)}`;
  }
  return raw;
}

function cleanQuoteText(raw: string): string {
  return raw.replace(/\*\*/g, "").replace(/__/g, "").replace(/`/g, "").replace(/\s+/g, " ").trim();
}

function fixOpenerGrammar(raw: string): string {
  return raw.replace(/\bhiring a ([AEIOUaeiou])/g, "hiring an $1").replace(/\s*\u2014\s*/g, ", ");
}

export function CallDeskScreen({ onOpenLead, onToast }: CallDeskScreenProps) {
  const [data, setData] = useState<CallsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [selectedTz, setSelectedTz] = useState<string>("ALL");
  const [activeSignalId, setActiveSignalId] = useState<string>("");
  const [quickNote, setQuickNote] = useState("");
  const [saving, setSaving] = useState(false);

  const [modal, setModal] = useState<ModalMode>(null);
  const [contactName, setContactName] = useState("");
  const [contactRole, setContactRole] = useState("Office Manager");
  const [directEmail, setDirectEmail] = useState("");
  const [modalNotes, setModalNotes] = useState("");
  const [cbDate, setCbDate] = useState("");
  const [cbTime, setCbTime] = useState("10:00");
  const [formError, setFormError] = useState("");
  const dialogRef = useRef<HTMLDialogElement>(null);

  async function loadCalls(preserveSelection = true) {
    setLoading(true);
    setError("");
    try {
      const res = await api.getCalls();
      setData(res);
      const allCards = res.tz_groups.flatMap((g) => g.calls);
      if (allCards.length === 0) {
        setActiveSignalId("");
        return;
      }
      if (preserveSelection && activeSignalId && allCards.some((c) => c.signal_id === activeSignalId)) {
        return;
      }
      const nextUnlogged = allCards.find((c) => !c.last_outcome) || allCards[0];
      setActiveSignalId(nextUnlogged.signal_id);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load Call desk.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void loadCalls(false);
    const today = new Date().toISOString().slice(0, 10);
    setCbDate(today);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    if (modal && !dlg.open) dlg.showModal();
    if (!modal && dlg.open) dlg.close();
  }, [modal]);

  const visibleCards = useMemo(() => {
    if (!data) return [];
    if (selectedTz === "ALL") return data.tz_groups.flatMap((g) => g.calls);
    return data.tz_groups.find((g) => g.timezone === selectedTz)?.calls || [];
  }, [data, selectedTz]);

  const activeCard = useMemo(() => {
    const all = data?.tz_groups.flatMap((g) => g.calls) || [];
    return all.find((c) => c.signal_id === activeSignalId) || visibleCards[0] || all[0] || null;
  }, [data, activeSignalId, visibleCards]);

  function advanceToNext(allCards: CallCard[], loggedId: string) {
    const idx = allCards.findIndex((c) => c.signal_id === loggedId);
    const after = allCards.slice(idx + 1).find((c) => !c.last_outcome) || allCards.find((c) => c.signal_id !== loggedId && !c.last_outcome);
    if (after) setActiveSignalId(after.signal_id);
  }

  async function submitSimpleOutcome(card: CallCard, outcome: string) {
    if (outcome === "callback") {
      setFormError("");
      setContactName(card.named_contact || "");
      setModalNotes(quickNote);
      setModal({ kind: "callback", card });
      return;
    }
    if (outcome === "interested" || outcome === "meeting_booked") {
      setFormError("");
      setContactName(card.named_contact || "");
      setContactRole("Office Manager");
      setDirectEmail("");
      setModalNotes(quickNote);
      setModal({ kind: "positive", card, outcome });
      return;
    }

    setSaving(true);
    try {
      await api.logCallOutcome(card.signal_id, {
        outcome,
        notes: quickNote.trim(),
      });
      setQuickNote("");
      onToast(`Saved "${card.outcome_buttons.find((b) => b.code === outcome)?.label || outcome}" for ${card.organisation}.`);
      const all = data?.tz_groups.flatMap((g) => g.calls) || [];
      await loadCalls(true);
      advanceToNext(all, card.signal_id);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not save outcome.");
    } finally {
      setSaving(false);
    }
  }

  async function submitModalForm(e: React.FormEvent) {
    e.preventDefault();
    if (!modal) return;
    setFormError("");

    if (modal.kind === "callback") {
      if (!cbDate || !cbTime) {
        setFormError("Choose both a callback date and local practice time.");
        return;
      }
      setSaving(true);
      try {
        await api.logCallOutcome(modal.card.signal_id, {
          outcome: "callback",
          contact_name: contactName.trim(),
          notes: modalNotes.trim(),
          callback_local_iso: `${cbDate}T${cbTime}:00`,
        });
        const orgName = modal.card.organisation;
        const loggedId = modal.card.signal_id;
        setModal(null);
        setQuickNote("");
        onToast(`Callback scheduled for ${orgName}.`);
        const all = data?.tz_groups.flatMap((g) => g.calls) || [];
        await loadCalls(true);
        advanceToNext(all, loggedId);
      } catch (err) {
        setFormError(err instanceof Error ? err.message : "Could not save callback.");
      } finally {
        setSaving(false);
      }
      return;
    }

    if (!contactName.trim()) {
      setFormError("Enter the name of the person you spoke with.");
      return;
    }
    setSaving(true);
    try {
      await api.logCallOutcome(modal.card.signal_id, {
        outcome: modal.outcome,
        contact_name: contactName.trim(),
        contact_role: contactRole.trim(),
        direct_email: directEmail.trim(),
        notes: modalNotes.trim(),
      });
      const orgName = modal.card.organisation;
      const loggedId = modal.card.signal_id;
      setModal(null);
      setQuickNote("");
      onToast(
        modal.outcome === "meeting_booked"
          ? `Meeting booked saved for ${orgName} and flagged as a hot lead.`
          : `Interested lead saved for ${orgName}.`
      );
      const all = data?.tz_groups.flatMap((g) => g.calls) || [];
      await loadCalls(true);
      advanceToNext(all, loggedId);
    } catch (err) {
      setFormError(err instanceof Error ? err.message : "Could not save hot lead.");
    } finally {
      setSaving(false);
    }
  }

  async function copyPhone(phone: string) {
    try {
      await navigator.clipboard.writeText(phone);
      onToast(`Copied ${phone}`);
    } catch {
      onToast(`Phone number: ${phone}`);
    }
  }

  function liveBadgeClass(st: CallCard["live_status"]): string {
    if (st === "open_now") return "state-badge ok";
    if (st === "opens_at") return "state-badge warn";
    return "state-badge danger";
  }

  if (loading && !data) {
    return (
      <section className="panel loading-skeleton-shell" aria-live="polite">
        <h1 className="page-title">Call desk</h1>
        <p className="meta-line">Loading tonight's call list...</p>
      </section>
    );
  }

  if (error || !data) {
    return (
      <section className="panel" role="alert">
        <h1 className="page-title">Call desk</h1>
        <p className="status-sentence">{error || "Could not load Call desk."}</p>
        <button type="button" className="btn-primary" onClick={() => void loadCalls(false)}>
          Try again
        </button>
      </section>
    );
  }

  return (
    <>
      <div className="page-title-stack">
        <div className="page-header-row wrap-mobile">
          <h1 className="page-title">Call desk</h1>
          <button type="button" className="btn-ghost" onClick={() => void loadCalls(true)}>
            Refresh list
          </button>
        </div>
        <p className="meta-line tabular">
          {data.active_list_label} | Progress: {data.sprint20_progress.logged} of {data.sprint20_progress.total} logged
        </p>
      </div>

      {/* Live tonight counter */}
      <section className="panel" aria-label="Tonight session summary" style={{ padding: "14px var(--space-lg)" }}>
        <div className="session-strip">
          <div className="session-stat">
            <span className="session-val tabular">{data.session_counter.dials}</span>
            <span className="meta-line">Dials tonight</span>
          </div>
          <div className="session-stat">
            <span className="session-val tabular">{data.session_counter.connects}</span>
            <span className="meta-line">Connects</span>
          </div>
          <div className="session-stat">
            <span className="session-val tabular">{data.session_counter.decision_makers}</span>
            <span className="meta-line">Decision-makers</span>
          </div>
          <div className="session-stat">
            <span className="session-val tabular">{data.session_counter.interested}</span>
            <span className="meta-line">Interested</span>
          </div>
        </div>
      </section>

      <div className="calls-layout">
        {/* Time-zone grouped queue */}
        <section className="panel" aria-label="Time zone call queue">
          <h2 className="panel-heading tabular">Call queue ({visibleCards.length})</h2>
          <div className="tz-selector" role="tablist" aria-label="Filter by time zone">
            <button
              type="button"
              role="tab"
              aria-selected={selectedTz === "ALL"}
              className="tz-tab tabular"
              onClick={() => setSelectedTz("ALL")}
            >
              All ({data.total_calls})
            </button>
            {data.tz_groups.map((grp) => (
              <button
                key={grp.timezone}
                type="button"
                role="tab"
                aria-selected={selectedTz === grp.timezone}
                className="tz-tab tabular"
                onClick={() => setSelectedTz(grp.timezone)}
              >
                {grp.timezone} ({grp.calls.length})
              </button>
            ))}
          </div>

          <ul className="queue-list">
            {visibleCards.map((c, idx) => (
              <li key={c.signal_id || `${c.row_order}-${c.organisation}`}>
                <button
                  type="button"
                  className="queue-btn"
                  aria-current={activeCard?.signal_id === c.signal_id ? "true" : undefined}
                  onClick={() => setActiveSignalId(c.signal_id)}
                >
                  <span className="queue-btn-title tabular">
                    {idx + 1}. {c.organisation}
                  </span>
                  <span className="queue-btn-sub tabular">
                    {c.city}, {c.state} · {c.live_badge}
                  </span>
                  <span className="queue-btn-sub tabular">
                    {c.last_outcome
                      ? `Logged: ${c.outcome_buttons.find((b) => b.code === c.last_outcome)?.label || c.last_outcome.replace(/_/g, " ")} (${c.previous_attempts} ${c.previous_attempts === 1 ? "attempt" : "attempts"})`
                      : `Call window: ${c.call_window_ist}`}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </section>

        {/* Focused active lead card */}
        <section className="panel" aria-label="Current practice card">
          {!activeCard ? (
            <p className="status-sentence">No calls remaining in this list.</p>
          ) : (
            <>
              <div className="page-header-row wrap-mobile">
                <div>
                  <h2 className="practice-title">{activeCard.organisation}</h2>
                  <p className="meta-line tabular">
                    {activeCard.specialty} | {activeCard.city}, {activeCard.state} | Local time: {activeCard.local_time_now}
                  </p>
                  <p className="meta-line">
                    {activeCard.signal_strength_label || "Hiring for a billing role"} | {activeCard.confidence_label}
                  </p>
                </div>
                <span className={`${liveBadgeClass(activeCard.live_status)} tabular`}>
                  <span className="state-dot-sm" aria-hidden="true" />
                  {activeCard.live_badge}
                </span>
              </div>

              <div className="call-card-phone-row">
                {activeCard.phone ? (
                  <>
                    <a href={`tel:${activeCard.phone}`} className="phone-tel-link tabular">
                      {formatUsPhone(activeCard.phone)}
                    </a>
                    <button
                      type="button"
                      className="btn-ghost"
                      onClick={() => void copyPhone(activeCard.phone)}
                    >
                      Copy number
                    </button>
                  </>
                ) : (
                  <span className="status-sentence">No working phone number recorded</span>
                )}
                {activeCard.named_contact ? (
                  <span className="meta-line">Contact: {activeCard.named_contact}</span>
                ) : null}
                {onOpenLead && activeCard.signal_id ? (
                  <button
                    type="button"
                    className="btn-ghost"
                    onClick={() => onOpenLead(activeCard.signal_id)}
                  >
                    Open full story
                  </button>
                ) : null}
              </div>

              <div>
                <p className="script-title tabular">
                  Why we are calling ({activeCard.signal_job_title || "Billing role"}, posted {activeCard.signal_date})
                </p>
                <blockquote className="quote-box">
                  "{cleanQuoteText(activeCard.verbatim_signal_quote)}"
                </blockquote>
              </div>

              <div className="script-block">
                <h3 className="script-title">What to say (decision-maker opener)</h3>
                <p>{fixOpenerGrammar(activeCard.opener_text)}</p>
                <h3 className="script-title">If reception or gatekeeper answers</h3>
                <p>{activeCard.gatekeeper_script}</p>
              </div>

              {activeCard.previous_attempts > 0 ? (
                <p className="meta-line tabular">
                  Previous attempts: {activeCard.previous_attempts} (last outcome:{" "}
                  {activeCard.last_outcome
                    ? activeCard.outcome_buttons.find((b) => b.code === activeCard.last_outcome)?.label ||
                      activeCard.last_outcome.replace(/_/g, " ")
                    : "None"}
                  {activeCard.notes ? `, note: ${activeCard.notes}` : ""})
                </p>
              ) : null}

              <div className="script-block">
                <div className="field-group">
                  <label htmlFor="quick-call-note" className="field-label">
                    Optional call note (saved with whichever button you click)
                  </label>
                  <textarea
                    id="quick-call-note"
                    rows={3}
                    className="field-textarea"
                    placeholder="For example: Spoke with receptionist Mary, billing manager returns at 2 PM"
                    value={quickNote}
                    onChange={(e) => setQuickNote(e.target.value)}
                  />
                </div>

                <h3 className="script-title">Log call outcome (one click)</h3>
                <div className="outcomes-grid">
                  {activeCard.outcome_buttons.map((btn) => {
                    const cls =
                      btn.code === "meeting_booked"
                        ? "outcome-btn positive"
                        : btn.code === "interested"
                        ? "outcome-btn secondary-pos"
                        : btn.code === "wrong_number" || btn.code === "not_interested"
                        ? "outcome-btn caution"
                        : "outcome-btn";
                    return (
                      <button
                        key={btn.code}
                        type="button"
                        disabled={saving}
                        className={cls}
                        onClick={() => void submitSimpleOutcome(activeCard, btn.code)}
                      >
                        {btn.label}
                      </button>
                    );
                  })}
                </div>
              </div>
            </>
          )}
        </section>
      </div>

      {/* Callback or Interested / Meeting Booked short modal */}
      <dialog
        ref={dialogRef}
        className="console-dialog"
        aria-label={modal?.kind === "callback" ? "Schedule callback" : "Save interested contact"}
        onClose={() => setModal(null)}
      >
        {modal ? (
          <form onSubmit={(e) => void submitModalForm(e)}>
            <h2 className="panel-heading">
              {modal.kind === "callback"
                ? `Schedule callback: ${modal.card.organisation}`
                : modal.outcome === "meeting_booked"
                ? `Meeting booked: ${modal.card.organisation}`
                : `Interested lead: ${modal.card.organisation}`}
            </h2>
            {modal.kind === "callback" ? (
              <>
                <p className="meta-line">Enter date and time in the practice's local time zone ({modal.card.timezone}).</p>
                <div className="field-group">
                  <label htmlFor="cb-date" className="field-label">Callback date</label>
                  <input
                    id="cb-date"
                    type="date"
                    required
                    className="field-input"
                    value={cbDate}
                    onChange={(e) => setCbDate(e.target.value)}
                  />
                </div>
                <div className="field-group">
                  <label htmlFor="cb-time" className="field-label">Callback local time</label>
                  <input
                    id="cb-time"
                    type="time"
                    required
                    className="field-input"
                    value={cbTime}
                    onChange={(e) => setCbTime(e.target.value)}
                  />
                </div>
                <div className="field-group">
                  <label htmlFor="cb-contact" className="field-label">Who asked for a callback</label>
                  <input
                    id="cb-contact"
                    type="text"
                    autoComplete="name"
                    className="field-input"
                    value={contactName}
                    onChange={(e) => setContactName(e.target.value)}
                  />
                </div>
              </>
            ) : (
              <>
                <p className="meta-line">Saving creates a Hot Lead entry and sends your alert if Telegram/email alerts are connected.</p>
                <div className="field-group">
                  <label htmlFor="pos-name" className="field-label">Contact name (required)</label>
                  <input
                    id="pos-name"
                    type="text"
                    required
                    autoComplete="name"
                    className="field-input"
                    value={contactName}
                    onChange={(e) => setContactName(e.target.value)}
                  />
                </div>
                <div className="field-group">
                  <label htmlFor="pos-role" className="field-label">Role</label>
                  <input
                    id="pos-role"
                    type="text"
                    autoComplete="organization-title"
                    className="field-input"
                    value={contactRole}
                    onChange={(e) => setContactRole(e.target.value)}
                  />
                </div>
                <div className="field-group">
                  <label htmlFor="pos-email" className="field-label">Direct email</label>
                  <input
                    id="pos-email"
                    type="email"
                    inputMode="email"
                    autoComplete="email"
                    className="field-input"
                    value={directEmail}
                    onChange={(e) => setDirectEmail(e.target.value)}
                  />
                </div>
              </>
            )}

            <div className="field-group">
              <label htmlFor="modal-notes" className="field-label">Notes</label>
              <textarea
                id="modal-notes"
                rows={3}
                className="field-textarea"
                value={modalNotes}
                onChange={(e) => setModalNotes(e.target.value)}
              />
            </div>

            {formError ? <p className="state-badge danger" role="alert">{formError}</p> : null}

            <div className="dialog-actions">
              <button type="button" className="btn-ghost" onClick={() => setModal(null)}>
                Cancel
              </button>
              <button type="submit" disabled={saving} className="btn-primary">
                {saving ? "Saving..." : "Save outcome"}
              </button>
            </div>
          </form>
        ) : null}
      </dialog>
    </>
  );
}
