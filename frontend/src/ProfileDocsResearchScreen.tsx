import { useEffect, useState } from "react";
import {
  api,
  type BusinessProfileData,
  type ProfileDocumentItem,
  type ToolRegistryItem,
} from "./api";

interface ProfileDocsResearchScreenProps {
  onToast: (msg: string) => void;
}

type SubTab = "profile" | "documents" | "research";

export function ProfileDocsResearchScreen({ onToast }: ProfileDocsResearchScreenProps) {
  const [subTab, setSubTab] = useState<SubTab>("profile");
  const [profile, setProfile] = useState<BusinessProfileData | null>(null);
  const [docs, setDocs] = useState<ProfileDocumentItem[]>([]);
  const [tools, setTools] = useState<ToolRegistryItem[]>([]);
  const [categories, setCategories] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  // Document upload form
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [docCategory, setDocCategory] = useState("case_study");
  const [docNotes, setDocNotes] = useState("");

  // Research discovery form
  const [resQuery, setResQuery] = useState("email verification OR clinic enrichment");
  const [resCat, setResCat] = useState("github_repos");
  const [toolName, setToolName] = useState("");
  const [toolCat, setToolCat] = useState("apis");
  const [toolUrl, setToolUrl] = useState("");
  const [toolCls, setToolCls] = useState<"adopt_now" | "test_later" | "reject">("test_later");
  const [toolGap, setToolGap] = useState("");
  const [toolDup, setToolDup] = useState("");
  const [toolSetupCost, setToolSetupCost] = useState("$0");
  const [toolMonthlyCost, setToolMonthlyCost] = useState("$0");
  const [toolMaintRisk, setToolMaintRisk] = useState("low");
  const [toolCompRisk, setToolCompRisk] = useState("low");
  const [toolImprove, setToolImprove] = useState("");

  async function refreshAll() {
    setLoading(true);
    try {
      const [pRes, dRes, tRes] = await Promise.all([
        api.getProfile(),
        api.listDocuments(),
        api.listResearchTools(),
      ]);
      setProfile(pRes.profile);
      setDocs(dRes.items);
      setTools(tRes.items);
      setCategories(tRes.categories);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not load business profile.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refreshAll();
  }, []);

  async function handleSaveProfile(e: React.FormEvent) {
    e.preventDefault();
    if (!profile) return;
    setSaving(true);
    try {
      const res = await api.updateProfile({
        business_name: profile.business_name,
        website_url: profile.website_url,
        offer: profile.offer,
        services: profile.services,
        target_customers: profile.target_customers,
        buyer_titles: profile.buyer_titles,
        geography: profile.geography,
        industries: profile.industries,
        exclusions: profile.exclusions,
        proof_case_studies: profile.proof_case_studies,
        pricing_model: profile.pricing_model,
        tone: profile.tone,
        compliance_notes: profile.compliance_notes,
        outreach_angles: profile.outreach_angles,
        owner_notes: profile.owner_notes,
      });
      setProfile(res.profile);
      onToast(
        res.profile.status === "active"
          ? "Business profile saved and activated."
          : "Saved draft; complete offer, services, and target customers to activate lead generation."
      );
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Failed to save profile.");
    } finally {
      setSaving(false);
    }
  }

  async function handleAnalyzeSite() {
    if (!profile?.website_url) {
      onToast("Enter a public website URL first.");
      return;
    }
    setSaving(true);
    try {
      const res = await api.analyzeWebsite(profile.website_url);
      if (res.suggestions && (res.suggestions.offer || res.suggestions.services)) {
        setProfile({
          ...profile,
          offer: profile.offer || res.suggestions.offer || "",
          services: profile.services || res.suggestions.services || "",
        });
        onToast("Website summary loaded into empty Offer/Services fields. Review and save.");
      } else {
        onToast(`Website check finished (${res.status}).`);
      }
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not inspect website.");
    } finally {
      setSaving(false);
    }
  }

  async function handleProposeIcp() {
    setSaving(true);
    try {
      await api.proposeIcp();
      onToast("ICP proposal generated from profile and uploaded documents. Queued in Settings -> Approvals.");
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not generate ICP proposal.");
    } finally {
      setSaving(false);
    }
  }

  async function handleUploadDoc(e: React.FormEvent) {
    e.preventDefault();
    if (!uploadFile) {
      onToast("Select a PDF, DOCX, TXT, or CSV file first.");
      return;
    }
    setSaving(true);
    try {
      const res = await api.uploadDocument(uploadFile, docCategory, docNotes);
      onToast(`Uploaded ${res.document.filename} and extracted ${res.document.claims.length} traceable claim(s).`);
      setUploadFile(null);
      setDocNotes("");
      await refreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Document upload failed.");
    } finally {
      setSaving(false);
    }
  }

  async function handleApproveClaim(claimId: number) {
    try {
      await api.approveClaim(claimId);
      onToast("Claim approved for active ICP and scoring context.");
      await refreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not approve claim.");
    }
  }

  async function handleRunDiscovery() {
    setSaving(true);
    try {
      const res = await api.discoverTools({ query: resQuery, category: resCat, allow_live_github: true });
      onToast(`Research agent added ${res.new_candidates} evaluated candidate(s) (no installs performed).`);
      await refreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Research scan failed.");
    } finally {
      setSaving(false);
    }
  }

  async function handleAddTool(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    try {
      await api.addToolEntry({
        name: toolName,
        category: toolCat,
        source_url: toolUrl,
        classification: toolCls,
        gap_filled: toolGap,
        duplicates_current: toolDup,
        setup_cost: toolSetupCost,
        monthly_cost: toolMonthlyCost,
        maintenance_risk: toolMaintRisk,
        compliance_risk: toolCompRisk,
        expected_improvement: toolImprove,
      });
      onToast("Tool entry logged to registry.");
      setToolName("");
      setToolUrl("");
      setToolGap("");
      await refreshAll();
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not add tool.");
    } finally {
      setSaving(false);
    }
  }

  if (loading && !profile) {
    return (
      <section className="panel loading-skeleton-shell" aria-live="polite">
        <h1 className="page-title">Business profile, documents & research</h1>
        <p className="meta-line">Loading isolated profile configuration...</p>
      </section>
    );
  }

  return (
    <>
      <div className="page-header-row wrap-mobile">
        <div className="page-title-stack">
          <h1 className="page-title">{profile?.business_name || "Business profile"} configuration</h1>
          <p className="meta-line tabular">
            Subdomain: {profile?.subdomain} | Status:{" "}
            {profile?.status === "active" ? "Active manual CRM" : "Needs business information"} | ICP v{profile?.icp_version || 1}
          </p>
        </div>
        <div className="filter-tabs" role="tablist" aria-label="Profile workspace views">
          <button type="button" role="tab" aria-selected={subTab === "profile"} className="filter-tab" onClick={() => setSubTab("profile")}>
            Business profile
          </button>
          <button type="button" role="tab" aria-selected={subTab === "documents"} className="filter-tab tabular" onClick={() => setSubTab("documents")}>
            Document library ({docs.length})
          </button>
          <button type="button" role="tab" aria-selected={subTab === "research"} className="filter-tab tabular" onClick={() => setSubTab("research")}>
            Research agent & tools ({tools.length})
          </button>
        </div>
      </div>

      {profile?.needs_business_info_message ? (
        <section className="status-banner panel" role="status">
          <div className="status-line-content">
            <span className="status-dot amber" aria-hidden="true" />
            <p className="status-sentence">{profile.needs_business_info_message}</p>
          </div>
        </section>
      ) : null}

      {subTab === "profile" && profile ? (
        <form className="panel" onSubmit={(e) => void handleSaveProfile(e)}>
          <div className="page-header-row wrap-mobile" style={{ marginBottom: "16px" }}>
            <h2 className="panel-heading" style={{ marginBottom: 0 }}>Business profile details (15 core fields)</h2>
            <div className="action-row-wrap">
              <button type="button" className="btn-ghost" disabled={saving} onClick={() => void handleAnalyzeSite()}>
                Read public website
              </button>
              <button type="button" className="btn-ghost" disabled={saving} onClick={() => void handleProposeIcp()}>
                Propose ICP from docs
              </button>
              <button type="submit" className="btn-primary" disabled={saving}>
                {saving ? "Saving..." : "Save business profile"}
              </button>
            </div>
          </div>

          <div className="settings-grid">
            <div className="field-group">
              <label htmlFor="bp-name" className="field-label">Business name</label>
              <input id="bp-name" type="text" className="field-input" value={profile.business_name} onChange={(e) => setProfile({ ...profile, business_name: e.target.value })} />
            </div>
            <div className="field-group">
              <label htmlFor="bp-web" className="field-label">Website URL</label>
              <input id="bp-web" type="url" className="field-input" value={profile.website_url} onChange={(e) => setProfile({ ...profile, website_url: e.target.value })} />
            </div>
            <div className="field-group">
              <label htmlFor="bp-geo" className="field-label">Geography</label>
              <input id="bp-geo" type="text" className="field-input" value={profile.geography} onChange={(e) => setProfile({ ...profile, geography: e.target.value })} />
            </div>
            <div className="field-group">
              <label htmlFor="bp-ind" className="field-label">Industries</label>
              <input id="bp-ind" type="text" className="field-input" value={profile.industries} onChange={(e) => setProfile({ ...profile, industries: e.target.value })} />
            </div>
          </div>

          <div className="detail-grid-two" style={{ marginTop: "16px" }}>
            <div className="field-group">
              <label htmlFor="bp-price" className="field-label">Pricing model</label>
              <input id="bp-price" type="text" className="field-input" value={profile.pricing_model} onChange={(e) => setProfile({ ...profile, pricing_model: e.target.value })} />
            </div>
            <div className="field-group">
              <label htmlFor="bp-tone" className="field-label">Brand & outreach tone</label>
              <input id="bp-tone" type="text" className="field-input" value={profile.tone} onChange={(e) => setProfile({ ...profile, tone: e.target.value })} />
            </div>
            <div className="field-group">
              <label htmlFor="bp-offer" className="field-label">Core offer</label>
              <textarea id="bp-offer" rows={2} className="field-textarea" value={profile.offer} onChange={(e) => setProfile({ ...profile, offer: e.target.value })} />
            </div>
            <div className="field-group">
              <label htmlFor="bp-serv" className="field-label">Services</label>
              <textarea id="bp-serv" rows={2} className="field-textarea" value={profile.services} onChange={(e) => setProfile({ ...profile, services: e.target.value })} />
            </div>
            <div className="field-group">
              <label htmlFor="bp-cust" className="field-label">Target customers (ICP)</label>
              <textarea id="bp-cust" rows={2} className="field-textarea" value={profile.target_customers} onChange={(e) => setProfile({ ...profile, target_customers: e.target.value })} />
            </div>
            <div className="field-group">
              <label htmlFor="bp-titles" className="field-label">Buyer titles</label>
              <textarea id="bp-titles" rows={2} className="field-textarea" value={profile.buyer_titles} onChange={(e) => setProfile({ ...profile, buyer_titles: e.target.value })} />
            </div>
            <div className="field-group">
              <label htmlFor="bp-excl" className="field-label">Exclusions</label>
              <textarea id="bp-excl" rows={2} className="field-textarea" value={profile.exclusions} onChange={(e) => setProfile({ ...profile, exclusions: e.target.value })} />
            </div>
            <div className="field-group">
              <label htmlFor="bp-proof" className="field-label">Proof & case studies</label>
              <textarea id="bp-proof" rows={2} className="field-textarea" value={profile.proof_case_studies} onChange={(e) => setProfile({ ...profile, proof_case_studies: e.target.value })} />
            </div>
            <div className="field-group">
              <label htmlFor="bp-comp" className="field-label">Compliance notes</label>
              <textarea id="bp-comp" rows={2} className="field-textarea" value={profile.compliance_notes} onChange={(e) => setProfile({ ...profile, compliance_notes: e.target.value })} />
            </div>
            <div className="field-group">
              <label htmlFor="bp-angles" className="field-label">Outreach angles</label>
              <textarea id="bp-angles" rows={2} className="field-textarea" value={profile.outreach_angles} onChange={(e) => setProfile({ ...profile, outreach_angles: e.target.value })} />
            </div>
          </div>

          <div className="field-group" style={{ marginTop: "24px", marginBottom: 0 }}>
            <label htmlFor="bp-notes" className="field-label">Owner notes</label>
            <textarea id="bp-notes" rows={2} className="field-textarea" value={profile.owner_notes} onChange={(e) => setProfile({ ...profile, owner_notes: e.target.value })} />
          </div>
        </form>
      ) : null}

      {subTab === "documents" ? (
        <>
          <form className="panel" onSubmit={(e) => void handleUploadDoc(e)}>
            <h2 className="panel-heading">Upload business documents (isolated to {profile?.business_name})</h2>
            <p className="meta-line" style={{ marginBottom: "14px" }}>
              Supported formats: PDF, DOCX, TXT, CSV, MD. Every extracted ICP, exclusion, scoring, angle, or objection claim stays linked to its exact source document.
            </p>
            <div className="settings-grid">
              <div className="field-group">
                <label htmlFor="doc-file" className="field-label">Document file</label>
                <input id="doc-file" type="file" accept=".pdf,.docx,.txt,.csv,.md" className="field-input" onChange={(e) => setUploadFile(e.target.files?.[0] || null)} />
              </div>
              <div className="field-group">
                <label htmlFor="doc-cat" className="field-label">Document type</label>
                <select id="doc-cat" className="field-input" value={docCategory} onChange={(e) => setDocCategory(e.target.value)}>
                  <option value="website_notes">Website notes</option>
                  <option value="pitch_deck">Pitch deck</option>
                  <option value="case_study">Case study</option>
                  <option value="faq">FAQ</option>
                  <option value="sales_script">Sales script</option>
                  <option value="competitor_list">Competitor list</option>
                  <option value="past_client_list">Past client list</option>
                  <option value="other">Other</option>
                </select>
              </div>
              <div className="field-group">
                <label htmlFor="doc-note" className="field-label">Notes</label>
                <input id="doc-note" type="text" className="field-input" value={docNotes} onChange={(e) => setDocNotes(e.target.value)} />
              </div>
            </div>
            <div style={{ marginTop: "14px" }}>
              <button type="submit" className="btn-primary" disabled={saving}>
                {saving ? "Extracting..." : "Upload and extract traceable claims"}
              </button>
            </div>
          </form>

          <section className="panel" aria-label="Uploaded documents">
            <h2 className="panel-heading tabular">Stored documents & traceable claims ({docs.length})</h2>
            {docs.length === 0 ? (
              <p className="meta-line">No documents uploaded for {profile?.business_name} yet.</p>
            ) : (
              <ul className="row-list">
                {docs.map((doc) => (
                  <li key={doc.id} className="row-list-item">
                    <div className="lead-row-main">
                      <p className="status-sentence tabular">
                        {doc.filename} ({doc.doc_category.replace(/_/g, " ")}, {Math.max(1, Math.round(doc.file_size / 1024))} KB)
                      </p>
                      <p className="meta-line">{doc.preview}</p>
                      {doc.claims.length > 0 ? (
                        <ul className="kv-list" style={{ marginTop: "8px" }}>
                          {doc.claims.map((cl) => (
                            <li key={cl.id} className="kv-row">
                              <span className="kv-key">{cl.claim_type.toUpperCase()} ({cl.source_locator})</span>
                              <span className="kv-val">
                                {cl.claim_text}
                                {" "}
                                {cl.approved ? (
                                  <span className="state-badge ok">Approved by {cl.approved_by}</span>
                                ) : (
                                  <button type="button" className="inline-link-btn" onClick={() => void handleApproveClaim(cl.id)}>
                                    Approve claim
                                  </button>
                                )}
                              </span>
                            </li>
                          ))}
                        </ul>
                      ) : null}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </section>
        </>
      ) : null}

      {subTab === "research" ? (
        <>
          <section className="panel" aria-label="Research agent">
            <h2 className="panel-heading">Research agent discovery (read-only evaluation, zero auto-install)</h2>
            <div className="settings-grid">
              <div className="field-group">
                <label htmlFor="res-q" className="field-label">Search focus (GitHub repos, APIs, datasets)</label>
                <input id="res-q" type="text" className="field-input" value={resQuery} onChange={(e) => setResQuery(e.target.value)} />
              </div>
              <div className="field-group">
                <label htmlFor="res-cat" className="field-label">Category</label>
                <select id="res-cat" className="field-input" value={resCat} onChange={(e) => setResCat(e.target.value)}>
                  {categories.map((c) => (
                    <option key={c} value={c}>{c.replace(/_/g, " ")}</option>
                  ))}
                </select>
              </div>
            </div>
            <div style={{ marginTop: "12px" }}>
              <button type="button" className="btn-primary" disabled={saving} onClick={() => void handleRunDiscovery()}>
                {saving ? "Researching..." : "Run research discovery"}
              </button>
            </div>
          </section>

          <form className="panel" onSubmit={(e) => void handleAddTool(e)}>
            <h2 className="panel-heading">Evaluate tool or competitor idea manually</h2>
            <div className="settings-grid">
              <div className="field-group">
                <label htmlFor="tl-name" className="field-label">Tool or repo name</label>
                <input id="tl-name" type="text" required className="field-input" value={toolName} onChange={(e) => setToolName(e.target.value)} />
              </div>
              <div className="field-group">
                <label htmlFor="tl-cat" className="field-label">Category</label>
                <select id="tl-cat" className="field-input" value={toolCat} onChange={(e) => setToolCat(e.target.value)}>
                  {categories.map((c) => (
                    <option key={c} value={c}>{c.replace(/_/g, " ")}</option>
                  ))}
                </select>
              </div>
              <div className="field-group">
                <label htmlFor="tl-cls" className="field-label">Decision</label>
                <select id="tl-cls" className="field-input" value={toolCls} onChange={(e) => setToolCls(e.target.value as "adopt_now" | "test_later" | "reject")}>
                  <option value="adopt_now">Adopt now</option>
                  <option value="test_later">Test later</option>
                  <option value="reject">Reject</option>
                </select>
              </div>
              <div className="field-group">
                <label htmlFor="tl-url" className="field-label">Source URL</label>
                <input id="tl-url" type="url" className="field-input" value={toolUrl} onChange={(e) => setToolUrl(e.target.value)} />
              </div>
              <div className="field-group">
                <label htmlFor="tl-setup" className="field-label">Setup cost</label>
                <input id="tl-setup" type="text" className="field-input" value={toolSetupCost} onChange={(e) => setToolSetupCost(e.target.value)} />
              </div>
              <div className="field-group">
                <label htmlFor="tl-mo" className="field-label">Monthly cost (paid tools require approval)</label>
                <input id="tl-mo" type="text" className="field-input" value={toolMonthlyCost} onChange={(e) => setToolMonthlyCost(e.target.value)} />
              </div>
              <div className="field-group">
                <label htmlFor="tl-mrisk" className="field-label">Maintenance risk</label>
                <select id="tl-mrisk" className="field-input" value={toolMaintRisk} onChange={(e) => setToolMaintRisk(e.target.value)}>
                  <option value="low">Low</option>
                  <option value="medium">Medium</option>
                  <option value="high">High</option>
                </select>
              </div>
              <div className="field-group">
                <label htmlFor="tl-crisk" className="field-label">Compliance risk</label>
                <select id="tl-crisk" className="field-input" value={toolCompRisk} onChange={(e) => setToolCompRisk(e.target.value)}>
                  <option value="low">Low</option>
                  <option value="medium">Medium</option>
                  <option value="high">High</option>
                </select>
              </div>
            </div>
            <div className="detail-grid-two" style={{ marginTop: "12px" }}>
              <div className="field-group">
                <label htmlFor="tl-gap" className="field-label">What gap it fills</label>
                <input id="tl-gap" type="text" className="field-input" value={toolGap} onChange={(e) => setToolGap(e.target.value)} />
              </div>
              <div className="field-group">
                <label htmlFor="tl-dup" className="field-label">Duplicates current tools?</label>
                <input id="tl-dup" type="text" className="field-input" value={toolDup} onChange={(e) => setToolDup(e.target.value)} />
              </div>
            </div>
            <div className="field-group">
              <label htmlFor="tl-imp" className="field-label">Expected improvement to lead quality or conversion</label>
              <input id="tl-imp" type="text" className="field-input" value={toolImprove} onChange={(e) => setToolImprove(e.target.value)} />
            </div>
            <button type="submit" className="btn-primary" disabled={saving}>Add to Tool Registry</button>
          </form>

          <section className="panel" aria-label="Tool intelligence registry">
            <h2 className="panel-heading tabular">Tool Intelligence Registry ({tools.length})</h2>
            <ul className="row-list">
              {tools.map((tl) => (
                <li key={tl.id} className="row-list-item">
                  <div className="lead-row-main">
                    <p className="status-sentence">
                      {tl.name} ({tl.category.replace(/_/g, " ")})
                    </p>
                    <p className="meta-line">
                      Gap: {tl.gap_filled} | Duplicates: {tl.duplicates_current}
                    </p>
                    <p className="meta-line tabular">
                      Cost: setup {tl.setup_cost}, monthly {tl.monthly_cost} | Maintenance: {tl.maintenance_risk} | Compliance: {tl.compliance_risk} | Approval: {tl.approval_status}
                    </p>
                    {tl.expected_improvement ? <p className="meta-line">Impact: {tl.expected_improvement}</p> : null}
                  </div>
                  <span className={`state-badge ${tl.classification === "adopt_now" ? "ok" : tl.classification === "reject" ? "danger" : "warn"}`}>
                    <span className="state-dot-sm" aria-hidden="true" />
                    {tl.classification.replace(/_/g, " ")}
                  </span>
                </li>
              ))}
            </ul>
          </section>
        </>
      ) : null}
    </>
  );
}
