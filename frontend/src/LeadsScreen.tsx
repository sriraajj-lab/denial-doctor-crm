import { useEffect, useRef, useState } from "react";
import { api, type LeadsListResponse, type LeadSummaryItem } from "./api";

interface LeadsScreenProps {
  initialQueryString: string;
  onOpenLead: (signalId: string) => void;
  onNavigateUrl: (path: string) => void;
  onToast: (msg: string) => void;
}

const FILTER_TABS: Array<{ key: string; label: string }> = [
  { key: "all", label: "All leads" },
  { key: "to_call_tonight", label: "To call tonight" },
  { key: "ready", label: "Ready" },
  { key: "needs_research", label: "Needs research" },
  { key: "waiting_reply", label: "Waiting reply" },
  { key: "hot", label: "Hot" },
  { key: "excluded", label: "Excluded" },
  { key: "won", label: "Won" },
  { key: "lost", label: "Lost" },
];

const REASON_FILTER_LABELS: Record<string, string> = {
  specialty_mismatch: "Outside target specialties",
  no_actor: "Missing practice name",
  non_billing_signal: "No billing role or duties",
  staffing_agency: "Recruiting or staffing agency",
  billing_company: "Third-party billing vendor",
  mso_affiliated: "Large management group",
  too_large_post_resolve: "Too large (hospital or multi-site group)",
  too_large: "Too large (health system or enterprise)",
  fqhc: "Community health center (FQHC)",
  entity_location_mismatch: "Location mismatch",
  orthopaedic_enterprise: "Large orthopedic group",
};

function formatReasonFilterLabel(code: string): string {
  const clean = String(code || "").trim();
  if (!clean) return "";
  if (REASON_FILTER_LABELS[clean]) return REASON_FILTER_LABELS[clean];
  const prefix = clean.split(":")[0];
  if (prefix === "specialty_mismatch" && clean.includes(":")) {
    const sub = clean.split(":")[1].replace(/_/g, " ");
    return `Outside target specialties (${sub})`;
  }
  if (REASON_FILTER_LABELS[prefix]) return REASON_FILTER_LABELS[prefix];
  return clean.replace(/[_:]+/g, " ");
}

export function LeadsScreen({
  initialQueryString,
  onOpenLead,
  onNavigateUrl,
  onToast,
}: LeadsScreenProps) {
  const initParams = new URLSearchParams(initialQueryString);
  const [filter, setFilter] = useState(initParams.get("filter") || "all");
  const [q, setQ] = useState(initParams.get("q") || "");
  const [specialty, setSpecialty] = useState(initParams.get("specialty") || "");
  const [signalStrength, setSignalStrength] = useState(initParams.get("signal_strength") || "");
  const [reason, setReason] = useState(initParams.get("reason") || "");
  const [ids, setIds] = useState(initParams.get("ids") || "");
  const [batch, setBatch] = useState(initParams.get("batch") || "");
  const [onePerPractice, setOnePerPractice] = useState(
    initParams.get("one_per_practice") === "true"
  );
  const [offset, setOffset] = useState(Number(initParams.get("offset") || "0") || 0);
  const limit = 25;

  const [data, setData] = useState<LeadsListResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [showAddLead, setShowAddLead] = useState(false);
  const [addOrg, setAddOrg] = useState("");
  const [addWeb, setAddWeb] = useState("");
  const [addLoc, setAddLoc] = useState("");
  const [addSpec, setAddSpec] = useState("");
  const [addSource, setAddSource] = useState("");
  const [addSourceUrl, setAddSourceUrl] = useState("");
  const [addQuote, setAddQuote] = useState("");
  const [addWhy, setAddWhy] = useState("");
  const [addPhone, setAddPhone] = useState("");
  const [addEmail, setAddEmail] = useState("");
  const [addContact, setAddContact] = useState("");
  const [addSaving, setAddSaving] = useState(false);
  const addDialogRef = useRef<HTMLDialogElement>(null);

  useEffect(() => {
    const dlg = addDialogRef.current;
    if (!dlg) return;
    if (showAddLead && !dlg.open) dlg.showModal();
    if (!showAddLead && dlg.open) dlg.close();
  }, [showAddLead]);

  async function handleCreateLead(e: React.FormEvent) {
    e.preventDefault();
    setAddSaving(true);
    try {
      const res = await api.createLead({
        organisation: addOrg,
        website: addWeb,
        location: addLoc,
        specialty: addSpec,
        source: addSource,
        source_url: addSourceUrl,
        quote: addQuote,
        why_matches_icp: addWhy,
        phone: addPhone,
        email: addEmail,
        contact_name: addContact,
      });
      onToast(
        res.enrichment_status === "needs_research"
          ? "Lead saved as Needs research (missing source evidence)."
          : "Researched lead added cleanly."
      );
      setShowAddLead(false);
      setAddOrg("");
      setAddWeb("");
      setAddLoc("");
      setAddSpec("");
      setAddSource("");
      setAddSourceUrl("");
      setAddQuote("");
      setAddWhy("");
      setAddPhone("");
      setAddEmail("");
      setAddContact("");
      const refreshed = await api.getLeads(new URLSearchParams(window.location.search).toString());
      setData(refreshed);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not add lead.");
    } finally {
      setAddSaving(false);
    }
  }

  useEffect(() => {
    const p = new URLSearchParams(initialQueryString);
    setFilter(p.get("filter") || "all");
    setQ(p.get("q") || "");
    setSpecialty(p.get("specialty") || "");
    setSignalStrength(p.get("signal_strength") || "");
    setReason(p.get("reason") || "");
    setIds(p.get("ids") || "");
    setBatch(p.get("batch") || "");
    setOnePerPractice(p.get("one_per_practice") === "true");
    setOffset(Number(p.get("offset") || "0") || 0);
  }, [initialQueryString]);

  useEffect(() => {
    let active = true;
    async function load() {
      setLoading(true);
      setError("");
      try {
        const params = new URLSearchParams();
        params.set("filter", filter);
        params.set("limit", String(limit));
        params.set("offset", String(offset));
        if (q.trim()) params.set("q", q.trim());
        if (specialty) params.set("specialty", specialty);
        if (signalStrength) params.set("signal_strength", signalStrength);
        if (reason) params.set("reason", reason);
        if (ids) params.set("ids", ids);
        if (batch) params.set("batch", batch);
        if (onePerPractice) params.set("one_per_practice", "true");
        const res = await api.getLeadsByUrl(params);
        if (active) setData(res);
      } catch (err) {
        if (active) setError(err instanceof Error ? err.message : "Could not load leads.");
      } finally {
        if (active) setLoading(false);
      }
    }
    void load();
    return () => {
      active = false;
    };
  }, [filter, q, specialty, signalStrength, reason, ids, batch, onePerPractice, offset]);

  function resetSpecialQueryFilters(nextFilter: string) {
    setFilter(nextFilter);
    setReason("");
    setIds("");
    setBatch("");
    setOffset(0);
    onNavigateUrl(`/leads?filter=${encodeURIComponent(nextFilter)}`);
  }

  function callBadgeClass(st?: LeadSummaryItem["call_status"]): string {
    if (st === "open_now") return "state-badge ok";
    if (st === "opens_at") return "state-badge warn";
    return "state-badge danger";
  }

  if (loading && !data) {
    return (
      <section className="panel loading-skeleton-shell" aria-live="polite">
        <h1 className="page-title">Leads</h1>
        <p className="meta-line">Loading practices and signals...</p>
      </section>
    );
  }

  if (error || !data) {
    return (
      <section className="panel" role="alert">
        <h1 className="page-title">Leads</h1>
        <p className="status-sentence">{error || "Could not load leads."}</p>
        <button type="button" className="btn-primary" onClick={() => resetSpecialQueryFilters("all")}>
          Reload all leads
        </button>
      </section>
    );
  }

  const counts = data.filter_counts || {};
  const reviewCard = data.review_queue_card;

  return (
    <>
      <div className="page-header-row wrap-mobile">
        <div className="page-title-stack">
          <h1 className="page-title">Leads</h1>
          <p className="meta-line tabular">
            Showing {data.items.length} of {data.total} matching records
            {reason ? ` | Reason: ${formatReasonFilterLabel(reason)}` : ""}
            {ids ? " | Filtered from Today funnel" : ""}
          </p>
        </div>
        <div className="action-row-wrap">
          <button type="button" className="btn-primary" onClick={() => setShowAddLead(true)}>
            Add researched lead
          </button>
          {(reason || ids || batch || filter !== "all" || specialty || signalStrength || q || onePerPractice) ? (
            <button
              type="button"
              className="btn-ghost"
              onClick={() => {
                setQ("");
                setSpecialty("");
                setSignalStrength("");
                setOnePerPractice(false);
                resetSpecialQueryFilters("all");
                onToast("Cleared lead filters.");
              }}
            >
              Clear filters
            </button>
          ) : null}
        </div>
      </div>

      {/* Weekly 10-signal review card (Screen 2 home, never Today) */}
      {reviewCard && filter !== "review_queue" ? (
        <section className="panel status-banner" aria-label={reviewCard.title}>
          <div>
            <h2 className="panel-heading">{reviewCard.title}</h2>
            <p className="meta-line tabular">
              {reviewCard.backlog_total} borderline signals queued for this week's review sample.
            </p>
          </div>
          <button
            type="button"
            className="btn-ghost"
            onClick={() => {
              setFilter("review_queue");
              setBatch("weekly");
              setOffset(0);
              onNavigateUrl("/leads?filter=review_queue&batch=weekly&limit=10");
            }}
          >
            {reviewCard.action_label}
          </button>
        </section>
      ) : null}

      {/* Filter & Search Bar */}
      <section className="panel" aria-label="Search and filter leads">
        <div className="filter-tabs-row" role="tablist" aria-label="Lead status filters">
          {FILTER_TABS.map((t) => {
            const c = counts[t.key];
            return (
              <button
                key={t.key}
                type="button"
                role="tab"
                aria-selected={filter === t.key}
                className="tz-tab tabular"
                onClick={() => resetSpecialQueryFilters(t.key)}
              >
                {t.label}
                {typeof c === "number" ? ` (${c})` : ""}
              </button>
            );
          })}
          {typeof counts.review_queue === "number" || filter === "review_queue" ? (
            <button
              type="button"
              role="tab"
              aria-selected={filter === "review_queue"}
              className="tz-tab tabular"
              onClick={() => {
                setFilter("review_queue");
                setBatch("weekly");
                setOffset(0);
                onNavigateUrl("/leads?filter=review_queue&batch=weekly&limit=10");
              }}
            >
              Weekly review ({reviewCard?.sample_count ?? 10})
            </button>
          ) : null}
        </div>

        <div className="filter-grid">
          <div className="field-group">
            <label htmlFor="leads-search" className="field-label">
              Search practice, city, state, or quote
            </label>
            <input
              id="leads-search"
              type="search"
              className="field-input"
              placeholder="e.g. Valley Pain or OB/GYN"
              value={q}
              onChange={(e) => {
                setQ(e.target.value);
                setOffset(0);
              }}
            />
          </div>

          <div className="field-group">
            <label htmlFor="leads-specialty" className="field-label">
              Specialty
            </label>
            <select
              id="leads-specialty"
              className="field-input"
              value={specialty}
              onChange={(e) => {
                setSpecialty(e.target.value);
                setOffset(0);
              }}
            >
              <option value="">All specialties</option>
              <option value="obgyn">OB-GYN & Women's Health</option>
              <option value="pain_management">Pain Management</option>
              <option value="internal_medicine">Internal Medicine</option>
            </select>
          </div>

          <div className="field-group">
            <label htmlFor="leads-strength" className="field-label">
              Signal role type
            </label>
            <select
              id="leads-strength"
              className="field-input"
              value={signalStrength}
              onChange={(e) => {
                setSignalStrength(e.target.value);
                setOffset(0);
              }}
            >
              <option value="">All roles</option>
              <option value="strong">Hiring for a billing role</option>
              <option value="weak">Hiring front-desk staff with billing duties</option>
            </select>
          </div>

          <label className="check-row">
            <input
              type="checkbox"
              className="check-box"
              checked={onePerPractice}
              onChange={(e) => {
                setOnePerPractice(e.target.checked);
                setOffset(0);
              }}
            />
            One lead per practice
          </label>
        </div>
      </section>

      {/* Results List */}
      <section className="panel" aria-label="Matching leads">
        {data.items.length === 0 ? (
          <p className="status-sentence">No matching practices for the current filters.</p>
        ) : (
          <ul className="row-list">
            {data.items.map((row) => {
              const isGateOrReview = filter === "rejected" || filter === "review_queue";
              return (
                <li key={row.signal_id} className="row-list-item">
                  <div className="lead-row-main">
                    <div className="lead-row-meta">
                      <span className="status-sentence">
                        {row.organisation}
                        {row.city || row.state ? ` (${[row.city, row.state].filter(Boolean).join(", ")})` : ""}
                      </span>
                      {row.call_status_badge ? (
                        <span className={`${callBadgeClass(row.call_status)} tabular`}>
                          <span className="state-dot-sm" aria-hidden="true" />
                          {row.call_status_badge}
                        </span>
                      ) : null}
                    </div>
                    <p className="meta-line tabular">
                      {row.specialty}
                      {row.signal_strength_label ? ` | ${row.signal_strength_label}` : ""}
                      {row.why_lead ? ` | ${row.why_lead}` : ""}
                    </p>
                    <p className="meta-line">
                      {row.confidence_label}
                      {row.stage_label && row.stage_label !== row.confidence_label ? ` | ${row.stage_label}` : ""}
                      {row.reason_label && row.reason_label !== "Verified" ? ` | ${row.reason_label}` : ""}
                    </p>
                  </div>

                  <div className="lead-row-actions">
                    {row.score > 0 ? <span className="status-sentence tabular">Score {row.score}</span> : null}
                    {!isGateOrReview ? (
                      <button
                        type="button"
                        className="btn-ghost"
                        onClick={() => onOpenLead(row.signal_id)}
                      >
                        Open story
                      </button>
                    ) : null}
                  </div>
                </li>
              );
            })}
          </ul>
        )}

        {data.total > limit ? (
          <div className="dialog-actions">
            <button
              type="button"
              className="btn-ghost"
              disabled={offset === 0}
              onClick={() => setOffset((o) => Math.max(0, o - limit))}
            >
              Previous
            </button>
            <button
              type="button"
              className="btn-ghost"
              disabled={offset + data.items.length >= data.total}
              onClick={() => setOffset((o) => o + limit)}
            >
              Next page
            </button>
          </div>
        ) : null}
      </section>

      <dialog ref={addDialogRef} className="console-dialog" onClose={() => setShowAddLead(false)}>
        <form onSubmit={(e) => void handleCreateLead(e)}>
          <h2 className="panel-heading">Add manual or researched lead</h2>
          <p className="meta-line" style={{ marginBottom: "12px" }}>
            Leads missing source and evidence quote are automatically marked "Needs research" and cannot be assigned for outreach yet.
          </p>
          <div className="settings-grid">
            <div className="field-group">
              <label htmlFor="al-org" className="field-label">Company / practice name</label>
              <input id="al-org" type="text" required className="field-input" value={addOrg} onChange={(e) => setAddOrg(e.target.value)} />
            </div>
            <div className="field-group">
              <label htmlFor="al-web" className="field-label">Website</label>
              <input id="al-web" type="url" className="field-input" value={addWeb} onChange={(e) => setAddWeb(e.target.value)} />
            </div>
            <div className="field-group">
              <label htmlFor="al-loc" className="field-label">Location (City, State)</label>
              <input id="al-loc" type="text" className="field-input" value={addLoc} onChange={(e) => setAddLoc(e.target.value)} />
            </div>
            <div className="field-group">
              <label htmlFor="al-spec" className="field-label">Specialty / industry</label>
              <input id="al-spec" type="text" className="field-input" value={addSpec} onChange={(e) => setAddSpec(e.target.value)} />
            </div>
            <div className="field-group">
              <label htmlFor="al-src" className="field-label">Source name</label>
              <input id="al-src" type="text" className="field-input" placeholder="e.g. Manual LinkedIn / Job board" value={addSource} onChange={(e) => setAddSource(e.target.value)} />
            </div>
            <div className="field-group">
              <label htmlFor="al-url" className="field-label">Source URL</label>
              <input id="al-url" type="url" className="field-input" value={addSourceUrl} onChange={(e) => setAddSourceUrl(e.target.value)} />
            </div>
            <div className="field-group">
              <label htmlFor="al-phone" className="field-label">Public phone</label>
              <input id="al-phone" type="text" className="field-input" value={addPhone} onChange={(e) => setAddPhone(e.target.value)} />
            </div>
            <div className="field-group">
              <label htmlFor="al-email" className="field-label">Public verified email</label>
              <input id="al-email" type="email" className="field-input" value={addEmail} onChange={(e) => setAddEmail(e.target.value)} />
            </div>
          </div>
          <div className="field-group">
            <label htmlFor="al-cname" className="field-label">Public contact name</label>
            <input id="al-cname" type="text" className="field-input" value={addContact} onChange={(e) => setAddContact(e.target.value)} />
          </div>
          <div className="field-group">
            <label htmlFor="al-quote" className="field-label">Exact evidence quote</label>
            <textarea id="al-quote" rows={2} className="field-textarea" value={addQuote} onChange={(e) => setAddQuote(e.target.value)} />
          </div>
          <div className="field-group">
            <label htmlFor="al-why" className="field-label">Why it matches ICP</label>
            <input id="al-why" type="text" className="field-input" value={addWhy} onChange={(e) => setAddWhy(e.target.value)} />
          </div>
          <div className="dialog-actions">
            <button type="button" className="btn-ghost" onClick={() => setShowAddLead(false)}>Cancel</button>
            <button type="submit" className="btn-primary" disabled={addSaving}>{addSaving ? "Saving..." : "Save lead"}</button>
          </div>
        </form>
      </dialog>
    </>
  );
}
