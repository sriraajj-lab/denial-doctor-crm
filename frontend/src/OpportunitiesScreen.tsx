import { useEffect, useState } from "react";
import { api, type OpportunitiesResponse, type OpportunityItem } from "./api";

interface OpportunitiesScreenProps {
  onOpenLead: (signalId: string) => void;
  onStartCalling: () => void;
  onToast: (msg: string) => void;
}

export function OpportunitiesScreen({
  onOpenLead,
  onStartCalling,
  onToast,
}: OpportunitiesScreenProps) {
  const [data, setData] = useState<OpportunitiesResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notesById, setNotesById] = useState<Record<string, string>>({});
  const [stagesById, setStagesById] = useState<Record<string, string>>({});
  const [valuesById, setValuesById] = useState<Record<string, string>>({});
  const [busyId, setBusyId] = useState("");

  async function refresh() {
    setLoading(true);
    setError("");
    try {
      const res = await api.getOpportunities();
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load hot leads.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refresh();
  }, []);

  async function decide(
    item: OpportunityItem,
    decision: "reply" | "book" | "mark_won" | "mark_lost" | "set_stage"
  ) {
    const note = (notesById[item.signal_id] || "").trim();
    if (decision === "reply" && !note) {
      onToast("Write the personal reply or call note first.");
      return;
    }
    setBusyId(item.signal_id);
    try {
      const res = await api.decideOpportunity(item.signal_id, {
        decision,
        note,
        reply_text: decision === "reply" ? note : undefined,
        stage: decision === "set_stage" ? (stagesById[item.signal_id] || item.opp_stage || "new") : undefined,
        value_estimate: valuesById[item.signal_id] || undefined,
      });
      setNotesById((prev) => ({ ...prev, [item.signal_id]: "" }));
      if (res.stop_controller_triggered) {
        onToast("Client signed. Pilot client limit reached and new outreach paused automatically.");
      } else {
        onToast("Saved hot lead decision.");
      }
      await refresh();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not update opportunity.");
    } finally {
      setBusyId("");
    }
  }

  if (loading && !data) {
    return (
      <section className="panel loading-skeleton-shell" aria-live="polite">
        <h1 className="page-title">Hot leads</h1>
        <p className="meta-line">Loading interested practices and meetings...</p>
      </section>
    );
  }

  if (error || !data) {
    return (
      <section className="panel" role="alert">
        <h1 className="page-title">Hot leads</h1>
        <p className="status-sentence">{error || "Could not load hot leads."}</p>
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
          <h1 className="page-title">Hot leads</h1>
          <p className="meta-line tabular">
            Practices that asked a question, showed interest, referred you, or booked a meeting.
          </p>
        </div>
        <button type="button" className="btn-ghost" onClick={() => void refresh()}>
          Refresh
        </button>
      </div>

      {/* Pilot client stop banner */}
      <section className="panel status-banner" aria-label="Pilot client limit">
        <div className="status-line-content">
          <span
            className={`status-dot ${data.stop_controller_triggered ? "amber" : "green"}`}
            aria-hidden="true"
          />
          <div>
            <p className="status-sentence tabular">
              Won clinics: {data.won_clients} of {data.client_stop_limit} pilot client limit
            </p>
            <p className="meta-line">
              {data.stop_controller_triggered
                ? "Pilot limit reached. New automated outreach stays paused until you increase the limit in Settings."
                : "Marking a practice as Won automatically pauses further cold outreach once you hit your pilot limit."}
            </p>
          </div>
        </div>
        <button type="button" className="btn-primary" onClick={onStartCalling}>
          Open Call desk
        </button>
      </section>

      {data.items.length === 0 ? (
        <section className="panel" aria-label="No hot leads yet">
          <h2 className="panel-heading">No hot leads yet</h2>
          <p>
            No practices have been marked Interested or Meeting booked yet. As soon as you log Interested or Meeting booked in Call desk, the practice appears right here for follow-up.
          </p>
        </section>
      ) : (
        <section className="panel" aria-label="Interested practices">
          <h2 className="panel-heading tabular">Active opportunities ({data.total})</h2>
          <ul className="row-list">
            {data.items.map((item) => (
              <li key={item.signal_id} className="row-list-item">
                <div className="lead-row-main">
                  <div className="lead-row-meta">
                    <button
                      type="button"
                      className="inline-link-btn"
                      onClick={() => onOpenLead(item.signal_id)}
                    >
                      {item.organisation}
                    </button>
                    <span className="meta-line tabular">
                      {item.specialty} | {[item.city, item.state].filter(Boolean).join(", ")} | {item.stage_label}
                    </span>
                  </div>

                  <p className="status-sentence">{item.evidence_text || item.response_text}</p>
                  {item.original_signal_quote ? (
                    <p className="meta-line">Signal quote: "{item.original_signal_quote}"</p>
                  ) : null}
                  <p className="meta-line tabular">
                    Channel: {item.source_channel || "manual"} | Trigger: {item.trigger || item.response_class} | Stage: {(item.opp_stage || item.stage_label).replace(/_/g, " ")}
                    {item.due_date ? ` | Due: ${item.due_date}` : ""}
                    {item.value_estimate ? ` | Est: ${item.value_estimate}` : ""}
                  </p>
                  <p className="meta-line">
                    Owner action: {item.owner_action_needed || item.recommended_next_step}
                    {item.contact_name ? ` | Contact: ${item.contact_name}` : ""}
                    {item.contact_role ? ` (${item.contact_role})` : ""}
                    {item.contact_email ? ` | Email: ${item.contact_email}` : ""}
                    {item.contact_phone || item.phone ? ` | Phone: ${item.contact_phone || item.phone}` : ""}
                  </p>

                  <div className="settings-grid" style={{ marginTop: "8px", marginBottom: "8px" }}>
                    <div className="field-group">
                      <label htmlFor={`opp-stage-${item.signal_id}`} className="field-label">Opportunity stage</label>
                      <select
                        id={`opp-stage-${item.signal_id}`}
                        className="field-input"
                        value={stagesById[item.signal_id] ?? item.opp_stage ?? "new"}
                        onChange={(e) => setStagesById((prev) => ({ ...prev, [item.signal_id]: e.target.value }))}
                      >
                        <option value="new">New</option>
                        <option value="owner_reviewing">Owner reviewing</option>
                        <option value="meeting_scheduled">Meeting scheduled</option>
                        <option value="proposal_sent">Proposal sent</option>
                        <option value="won">Won</option>
                        <option value="lost">Lost</option>
                      </select>
                    </div>
                    <div className="field-group">
                      <label htmlFor={`opp-val-${item.signal_id}`} className="field-label">Value estimate (optional)</label>
                      <input
                        id={`opp-val-${item.signal_id}`}
                        type="text"
                        className="field-input"
                        placeholder={item.value_estimate || "e.g. $2,500/mo"}
                        value={valuesById[item.signal_id] ?? ""}
                        onChange={(e) => setValuesById((prev) => ({ ...prev, [item.signal_id]: e.target.value }))}
                      />
                    </div>
                  </div>

                  <div className="field-group">
                    <label htmlFor={`opp-note-${item.signal_id}`} className="field-label">
                      Follow-up note or personal reply log
                    </label>
                    <input
                      id={`opp-note-${item.signal_id}`}
                      type="text"
                      className="field-input"
                      placeholder="Write reply sent, meeting slot, or closing note"
                      value={notesById[item.signal_id] || ""}
                      onChange={(e) =>
                        setNotesById((prev) => ({ ...prev, [item.signal_id]: e.target.value }))
                      }
                    />
                  </div>

                  <div className="action-row-wrap">
                    <button
                      type="button"
                      className="btn-primary"
                      disabled={busyId === item.signal_id}
                      onClick={() => void decide(item, "set_stage")}
                    >
                      Save stage
                    </button>
                    <button
                      type="button"
                      className="btn-ghost"
                      disabled={busyId === item.signal_id}
                      onClick={() => void decide(item, "book")}
                    >
                      Book meeting
                    </button>
                    <button
                      type="button"
                      className="btn-ghost"
                      disabled={busyId === item.signal_id}
                      onClick={() => void decide(item, "reply")}
                    >
                      Log reply
                    </button>
                    <button
                      type="button"
                      className="btn-ghost"
                      disabled={busyId === item.signal_id}
                      onClick={() => void decide(item, "mark_won")}
                    >
                      Mark won
                    </button>
                    <button
                      type="button"
                      className="btn-ghost"
                      disabled={busyId === item.signal_id}
                      onClick={() => void decide(item, "mark_lost")}
                    >
                      Mark not interested
                    </button>
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}
