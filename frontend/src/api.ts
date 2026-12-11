// Typed HTTP client for Manual-First AI Sales CRM with automatic CSRF header injection.

let _csrfToken = "";

export function setCsrfToken(tok: string) {
  _csrfToken = tok || "";
}

export function getCsrfToken(): string {
  return _csrfToken;
}

export interface ProfileSummaryBanner {
  tenant_id: string;
  subdomain: string;
  status: string;
  business_name: string;
  needs_business_info_message?: string;
}

export interface AuthUser {
  id: number;
  email: string;
  full_name: string;
  role: "owner" | "manager" | "employee";
  allowed_tenants: string[];
}

export interface AuthMeResponse {
  authenticated: boolean;
  needs_bootstrap: boolean;
  host: string;
  profile: ProfileSummaryBanner;
  user: AuthUser | null;
  csrf_token: string;
  access_denied_reason?: string;
}

export interface NeedsYouItem {
  type: string;
  count: number;
  label: string;
  action_label: string;
  drilldown_url: string;
  signal_ids?: string[];
  dead_letter_ids?: number[];
}

export interface FunnelStep {
  stage: string;
  label: string;
  count: number;
  drilldown_url: string;
  signal_ids?: string[];
  dropoff_count?: number;
  dropoff_label?: string;
  why_breakdown?: Array<{
    reason_code: string;
    label: string;
    count: number;
    drilldown_url: string;
  }>;
}

export interface TodayResponse {
  screen: string;
  help: { title: string; summary: string };
  profile?: {
    tenant_id: string;
    business_name: string;
    subdomain: string;
    status: string;
    needs_business_info: boolean;
    needs_business_info_message: string;
    automation_enabled: boolean;
  };
  window_days: number;
  window_start: string;
  status_line: {
    dot: "green" | "amber" | "red";
    text: string;
    global_paused: boolean;
    won_clients: number;
    client_stop_limit: number;
  };
  needs_you: {
    empty_message: string;
    total_items: number;
    items: NeedsYouItem[];
  };
  funnel: FunnelStep[];
  tonight_calls: {
    active_list_name: string;
    active_list_label: string;
    count: number;
    total_in_list: number;
    first_call_time_ist: string;
    daily_list_active: boolean;
    sprint20_logged: number;
    sprint20_total: number;
    next_sprint_queued_count: number;
    next_sprint_label: string;
    cta_url: string;
    signal_ids: string[];
  };
  channels: Array<{
    channel: string;
    name: string;
    state: string;
    note: string;
  }>;
}

export interface LeadSummaryItem {
  signal_id: string;
  organisation: string;
  specialty: string;
  city: string;
  state: string;
  local_time_now?: string;
  call_status?: string;
  call_status_badge?: string;
  why_lead: string;
  signal_strength?: string;
  signal_strength_label?: string;
  confidence_label: string;
  reason_label: string;
  score: number;
  score_band?: string;
  stage: string;
  stage_label: string;
  next_action: string;
  next_action_date: string | null;
  phone: string;
  website: string;
  email_status_label: string;
  enrichment_status?: string;
  contactability_score?: number;
  assigned_employee?: string;
  confidence_level?: string;
  suppressed: boolean;
  outreach_logged?: boolean;
  job_title?: string;
  quote?: string;
  technical_detail?: Record<string, string>;
}

export interface LeadsListResponse {
  screen: string;
  help: { title: string; summary: string };
  filter: string;
  total: number;
  limit: number;
  offset: number;
  filter_counts: Record<string, number>;
  review_queue_card?: {
    total_pending?: number;
    backlog_total?: number;
    title?: string;
    week_key?: string;
    sample_count?: number;
    action_label?: string;
    items: LeadSummaryItem[];
  };
  items: LeadSummaryItem[];
}

export interface LeadDetailResponse {
  screen: string;
  help: { title: string; summary: string };
  signal_id: string;
  header: {
    organisation: string;
    specialty: string;
    city: string;
    state: string;
    local_time_now: string;
    call_status: "open_now" | "opens_at" | "closed";
    call_status_badge: string;
    phone: string;
    website: string;
    npi_link: string;
    stage: string;
    stage_label?: string;
    suppressed: boolean;
  };
  signal_card: {
    quote: string;
    source_url: string;
    signal_date: string;
    signal_type_label: string;
    job_title: string;
    signal_strength?: string;
    signal_strength_label?: string;
    description_excerpt: string;
  };
  scoring: {
    score: number;
    band: string;
    reasons: string[];
  };
  verification: {
    confidence_label: string;
    reason_label: string;
    npi_match: {
      matched: boolean;
      org_name: string;
      city: string;
      state: string;
      phone: string;
      last_updated: string;
      taxonomy: string;
    };
    website_match: { matched: boolean; url: string; source: string };
    size_check: { passed: boolean; npi_location_count: string; notes: string };
    email_status: { verdict_label: string; contact_name: string; contact_title: string; contact_form_url: string };
    technical_detail: { tier: string; reason_code: string; npi: string; enterprise_markers: string; email_verdict: string };
  };
  draft_preview: { angle: string; phone_opener: string; email_preview: string };
  crm_fields?: {
    source: string;
    why_matches_icp: string;
    enrichment_status: string;
    contactability_score: number;
    assigned_employee: string;
    confidence_level: string;
    social_profiles_json: Record<string, string>;
    company_size: string;
    location_confidence: string;
    lead_notes: string;
    source_evidence_extra: string;
    email: string;
    phone: string;
    website: string;
  };
  activity_logs?: {
    emails: Array<Record<string, unknown>>;
    calls: Array<Record<string, unknown>>;
    social: Array<Record<string, unknown>>;
  };
  quality_flags?: Array<Record<string, unknown>>;
  outreach: Record<string, string>;
  timeline: Array<{ id: number; event_type: string; event_at: string | null; summary: string; details: Record<string, unknown> }>;
}

export interface OpportunityItem extends LeadSummaryItem {
  opportunity_id?: number | null;
  response_class: string;
  response_text: string;
  original_signal_quote: string;
  recommended_next_step: string;
  source_channel?: string;
  trigger?: string;
  evidence_text?: string;
  owner_action_needed?: string;
  due_date?: string;
  opp_stage?: string;
  value_estimate?: string;
  notes?: string;
  contact_name: string;
  contact_role?: string;
  contact_email: string;
  contact_phone?: string;
  actions: string[];
}

export interface OpportunitiesResponse {
  screen: string;
  help: { title: string; summary: string };
  won_clients: number;
  client_stop_limit: number;
  stop_controller_triggered: boolean;
  total: number;
  items: OpportunityItem[];
}

export interface HealthResponse {
  screen: string;
  help: { title: string; summary: string };
  status: string;
  database: { connected: boolean; total_leads?: number };
  disk_free_gb: number;
  scheduler_running: boolean;
  scheduled_jobs: Array<{ id: string; next_run_ist: string | null; trigger: string }>;
  jobs: Array<{ job_name: string; status: string; status_label: string; last_run: string | null; success_count: number; failure_count: number; next_run_ist: string | null }>;
  sources: Array<{ source: string; status: string; status_label: string; calls_used: number; calls_limit: number; calls_remaining: number | null; last_updated: string | null; message: string }>;
  pending_dead_letters: number;
  dead_letters: Array<{ id: number; job_name: string; stage: string; source: string; item_id: string; error_type: string; label: string; message: string; retry_count: number; created_at: string | null }>;
  keys: Record<string, { configured: boolean; status?: string; label?: string }>;
  channels: Record<string, { state: string; reason: string }>;
  guard_rails: { global_paused: boolean; pause_reason: string; won_clients: number; client_stop_limit: number; bounce_rate: number; complaint_rate: number; model_spend_today_usd: number; model_daily_cap_usd: number };
  recent_workflow_runs: Array<{ id: number; job_name: string; job_label?: string; stage: string; trigger_type: string; trigger_label?: string; status: string; status_label: string; started_at: string | null; finished_at: string | null; duration_ms: number | null; duration_label?: string; input_count: number; success_count: number; failure_count: number; error_message: string }>;
}

export interface SettingsResponse {
  screen: string;
  help: { title: string; summary: string };
  daily_caps: { adzuna_daily_call_cap: number; jobspy_daily_query_cap: number; call_list_daily_cap: number; call_cooldown_days: number };
  call_list_mode: { daily_list_active: boolean };
  alerts: { morning_digest_enabled: boolean; telegram_connected: boolean; alert_email_configured: boolean };
  client_stop_limit: number;
  quiet_hours: { local_start: string; local_end: string };
  specialties: string[];
  search_terms: { role_terms: string[]; specialty_terms: string[] };
  excluded_organisations: string[];
  sender_identity: { sender_name: string; postal_address: string };
  credential_status: Record<string, { configured: boolean }>;
}

export interface CallCard {
  signal_id: string;
  row_order: number;
  organisation: string;
  specialty: string;
  city: string;
  state: string;
  timezone: string;
  local_time_now: string;
  call_window_ist: string;
  live_status: "open_now" | "opens_at" | "closed";
  live_badge: string;
  phone: string;
  named_contact: string;
  signal_job_title: string;
  signal_strength?: string;
  signal_strength_label?: string;
  signal_type: string;
  signal_date: string;
  verbatim_signal_quote: string;
  confidence_label: string;
  score: number;
  angle: string;
  opener_text: string;
  gatekeeper_script: string;
  previous_attempts: number;
  last_outcome: string;
  last_called_at: string;
  notes: string;
  outcome_buttons: Array<{ code: string; label: string }>;
}

export interface CallsResponse {
  screen: string;
  help: { title: string; summary: string };
  active_list_name: string;
  active_list_label: string;
  daily_list_active: boolean;
  sprint20_progress: { logged: number; total: number; all_done: boolean };
  next_sprint_queued_count: number;
  session_counter: { dials: number; connects: number; decision_makers: number; interested: number };
  total_calls: number;
  tz_groups: Array<{ timezone: string; calls: CallCard[] }>;
}

export interface GlossaryResponse {
  glossary: Array<{ term: string; definition: string }>;
  screens: Record<string, { title: string; summary: string }>;
}

export interface BusinessProfileData {
  tenant_id: string;
  subdomain: string;
  status: string;
  business_name: string;
  website_url: string;
  offer: string;
  services: string;
  target_customers: string;
  buyer_titles: string;
  geography: string;
  industries: string;
  exclusions: string;
  proof_case_studies: string;
  pricing_model: string;
  tone: string;
  compliance_notes: string;
  outreach_angles: string;
  owner_notes: string;
  icp_version: number;
  icp_rules_json: Record<string, unknown>;
  needs_business_info_message: string;
}

export interface DocumentClaimItem {
  id: number;
  claim_type: string;
  claim_text: string;
  source_excerpt: string;
  source_locator: string;
  approved: boolean;
  approved_by: string;
}

export interface ProfileDocumentItem {
  id: number;
  filename: string;
  file_ext: string;
  file_size: number;
  doc_category: string;
  uploaded_by: string;
  notes: string;
  preview: string;
  created_at: string;
  claims: DocumentClaimItem[];
}

export interface WorkspaceResponse {
  tenant_id: string;
  profile_status: string;
  business_name: string;
  active_tab: string;
  tab_counts: Record<string, number>;
  tasks: Array<{
    id: number;
    signal_id: string;
    task_type: string;
    lead_name: string;
    why_now: string;
    suggested_action: string;
    script_draft: string;
    assigned_to: string;
    due_at: string | null;
    priority: string;
    status: string;
    lead_phone: string;
    lead_email: string;
    lead_location: string;
  }>;
  recent_email_logs: Array<Record<string, unknown>>;
  recent_call_logs: Array<Record<string, unknown>>;
  recent_social_logs: Array<Record<string, unknown>>;
  automation_enabled: boolean;
  lead_options: Array<{
    signal_id: string;
    organisation: string;
    phone: string;
    email: string;
    contact_name: string;
    enrichment_status: string;
  }>;
}

export interface DailyReportResponse {
  tenant_id?: string;
  business_name?: string;
  profile_status?: string;
  report_date: string;
  scope: string;
  metrics: {
    raw_leads_found: number;
    verified_leads_added: number;
    rejected_leads: number;
    top_rejection_reasons: Array<{ code: string; label: string; count: number }>;
    emails_manually_sent: number;
    email_replies: number;
    positive_email_replies: number;
    calls_attempted: number;
    calls_connected: number;
    decision_makers_reached: number;
    interested_call_outcomes: number;
    social_touches: number;
    social_replies: number;
    opportunities_created: number;
    qualified_leads_handed_to_owner: number;
    open_quality_flags_count: number;
    pending_tasks_count: number;
    total_manual_touches: number;
  };
  quality_metrics: Record<string, number>;
  employee_activity?: Array<{ employee: string; emails: number; calls: number; social: number; quality_flags: number }>;
  quality_flags?: Array<{ id: number; flag_code: string; employee_name: string; severity: string; description: string }>;
  active_opportunities?: Array<{ id: number; lead_name: string; stage: string; source_channel: string; next_step: string; due_date: string }>;
  tomorrow_plan: string;
  profiles?: DailyReportResponse[];
}

export interface QualityFlagItem {
  id: number;
  entity_type: string;
  entity_id: string;
  employee_name: string;
  flag_code: string;
  severity: string;
  description: string;
  status: string;
  resolution_note: string;
  created_at: string;
}

export interface ToolRegistryItem {
  id: number;
  name: string;
  category: string;
  source_url: string;
  classification: "adopt_now" | "test_later" | "reject";
  gap_filled: string;
  duplicates_current: string;
  setup_cost: string;
  monthly_cost: string;
  maintenance_risk: string;
  compliance_risk: string;
  expected_improvement: string;
  approval_status: string;
  notes: string;
}

export interface ApprovalItem {
  id: number;
  request_type: string;
  title: string;
  summary: string;
  requested_by: string;
  status: "pending" | "approved" | "rejected";
  reviewed_by: string;
  created_at: string;
  reviewed_at: string | null;
}

export interface HostingStatusResponse {
  active_profile: string;
  bound_subdomain: string;
  production_subdomains: Record<string, string>;
  security_posture: Record<string, boolean>;
  storage_isolation: Record<string, string>;
  dns_records_needed: Array<{ host: string; type: string; target: string; status: string }>;
}

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const method = (init?.method || "GET").toUpperCase();
  const headers = new Headers(init?.headers || {});
  const isFormData = typeof FormData !== "undefined" && init?.body instanceof FormData;
  if (!isFormData && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (method !== "GET" && method !== "HEAD" && _csrfToken) {
    headers.set("X-CSRF-Token", _csrfToken);
  }
  const resp = await fetch(url, {
    credentials: "include",
    ...init,
    headers,
  });
  const txt = await resp.text();
  if (!resp.ok) {
    let msg = `Request failed (${resp.status})`;
    try {
      const parsed = JSON.parse(txt);
      if (parsed.detail) msg = String(parsed.detail);
    } catch {
      if (txt) msg = txt;
    }
    throw new Error(msg);
  }
  return JSON.parse(txt) as T;
}

export const api = {
  getMe: () => fetchJson<AuthMeResponse>("/api/auth/me"),
  bootstrap: (payload: { email: string; full_name: string; password: string }) =>
    fetchJson<AuthMeResponse>("/api/auth/bootstrap", { method: "POST", body: JSON.stringify(payload) }),
  login: (payload: { email: string; password: string }) =>
    fetchJson<AuthMeResponse>("/api/auth/login", { method: "POST", body: JSON.stringify(payload) }),
  logout: () => fetchJson<{ logged_out: boolean }>("/api/auth/logout", { method: "POST" }),
  listUsers: () => fetchJson<{ items: AuthUser[]; tenant_id: string }>("/api/users"),
  createUser: (payload: { email: string; full_name: string; password: string; role: string; allowed_tenants?: string[] }) =>
    fetchJson<{ status: string; user: AuthUser }>("/api/users", { method: "POST", body: JSON.stringify(payload) }),

  getGlossary: () => fetchJson<GlossaryResponse>("/api/meta/glossary"),
  getToday: () => fetchJson<TodayResponse>("/api/today"),
  getCalls: () => fetchJson<CallsResponse>("/api/calls"),
  postCallOutcome: (
    signalId: string,
    payload: {
      outcome: string;
      contact_name?: string;
      contact_role?: string;
      direct_email?: string;
      notes?: string;
      callback_local_iso?: string;
      callback_at_utc?: string;
      minutes_spent?: number;
    }
  ) =>
    fetchJson<{ status: string; label: string; outcome: string; alert?: { sent?: boolean } }>(
      `/api/calls/${encodeURIComponent(signalId)}/outcome`,
      { method: "POST", body: JSON.stringify(payload) }
    ),
  logCallOutcome: (
    signalId: string,
    payload: {
      outcome: string;
      contact_name?: string;
      contact_role?: string;
      direct_email?: string;
      notes?: string;
      callback_local_iso?: string;
      callback_at_utc?: string;
      minutes_spent?: number;
    }
  ) =>
    fetchJson<{ status: string; label: string; outcome: string; alert?: { sent?: boolean } }>(
      `/api/calls/${encodeURIComponent(signalId)}/outcome`,
      { method: "POST", body: JSON.stringify(payload) }
    ),

  getLeads: (queryString: string) =>
    fetchJson<LeadsListResponse>(`/api/leads${queryString ? `?${queryString}` : ""}`),
  getLeadsByUrl: (params: URLSearchParams) =>
    fetchJson<LeadsListResponse>(`/api/leads?${params.toString()}`),
  createLead: (payload: Record<string, unknown>) =>
    fetchJson<{ status: string; signal_id: string; enrichment_status: string; tier: string }>(
      "/api/leads",
      { method: "POST", body: JSON.stringify(payload) }
    ),
  getLeadDetail: (signalId: string) =>
    fetchJson<LeadDetailResponse>(`/api/leads/${encodeURIComponent(signalId)}`),
  patchLeadCrm: (signalId: string, payload: Record<string, unknown>) =>
    fetchJson<{ status: string; signal_id: string }>(`/api/leads/${encodeURIComponent(signalId)}/crm`, {
      method: "PATCH",
      body: JSON.stringify(payload),
    }),
  actOnLead: (
    signalId: string,
    payload: { action: string; note?: string; reason?: string; callback_due_utc?: string; contact_name?: string; contact_title?: string; email?: string }
  ) =>
    fetchJson<{ status: string; action?: string; stage?: string; stop_controller_triggered?: boolean }>(
      `/api/leads/${encodeURIComponent(signalId)}/action`,
      { method: "POST", body: JSON.stringify(payload) }
    ),

  getWorkspace: (tab: string) => fetchJson<WorkspaceResponse>(`/api/workspace?tab=${encodeURIComponent(tab)}`),
  createTask: (payload: Record<string, unknown>) =>
    fetchJson<{ status: string; task: Record<string, unknown> }>("/api/workspace/tasks", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  completeTask: (taskId: number, outcome: string) =>
    fetchJson<{ status: string }>(`/api/workspace/tasks/${taskId}/complete`, {
      method: "POST",
      body: JSON.stringify({ outcome }),
    }),
  logEmail: (payload: Record<string, unknown>) =>
    fetchJson<{ status: string; opportunity_created: boolean; quality_flags_raised: unknown[] }>(
      "/api/workspace/log-email",
      { method: "POST", body: JSON.stringify(payload) }
    ),
  logCall: (payload: Record<string, unknown>) =>
    fetchJson<{ status: string; opportunity_created: boolean; quality_flags_raised: unknown[] }>(
      "/api/workspace/log-call",
      { method: "POST", body: JSON.stringify(payload) }
    ),
  logSocial: (payload: Record<string, unknown>) =>
    fetchJson<{ status: string; opportunity_created: boolean; quality_flags_raised: unknown[] }>(
      "/api/workspace/log-social",
      { method: "POST", body: JSON.stringify(payload) }
    ),

  getOpportunities: () => fetchJson<OpportunitiesResponse>("/api/opportunities"),
  decideOpportunity: (
    signalId: string,
    payload: { decision: string; note?: string; reply_text?: string; stage?: string; value_estimate?: string; due_date?: string; owner_action_needed?: string }
  ) =>
    fetchJson<{ status: string; stop_controller_triggered: boolean }>(
      `/api/opportunities/${encodeURIComponent(signalId)}/decision`,
      { method: "POST", body: JSON.stringify(payload) }
    ),

  getProfile: () => fetchJson<{ profile: BusinessProfileData; automation_enabled: boolean }>("/api/profile"),
  updateProfile: (payload: Partial<BusinessProfileData>) =>
    fetchJson<{ profile: BusinessProfileData }>("/api/profile", { method: "PATCH", body: JSON.stringify(payload) }),
  analyzeWebsite: (website_url: string) =>
    fetchJson<{ status: string; title?: string; suggestions?: Partial<BusinessProfileData>; error?: string }>(
      "/api/profile/analyze-website",
      { method: "POST", body: JSON.stringify({ website_url }) }
    ),
  proposeIcp: () => fetchJson<{ status: string; approval: ApprovalItem }>("/api/profile/propose-icp", { method: "POST" }),

  listDocuments: () => fetchJson<{ tenant_id: string; total: number; items: ProfileDocumentItem[] }>("/api/documents"),
  uploadDocument: (file: File, doc_category: string, notes: string) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("doc_category", doc_category);
    fd.append("notes", notes);
    return fetchJson<{ status: string; document: ProfileDocumentItem }>("/api/documents/upload", {
      method: "POST",
      body: fd,
    });
  },
  approveClaim: (claimId: number) =>
    fetchJson<{ status: string }>(`/api/documents/claims/${claimId}/approve`, { method: "POST" }),

  getDailyReport: () => fetchJson<DailyReportResponse>("/api/reports/daily"),
  getCombinedOwnerReport: () => fetchJson<DailyReportResponse>("/api/reports/owner-combined"),
  requestReportDelivery: (channel: string) =>
    fetchJson<{ status: string }>("/api/reports/daily/request-delivery", {
      method: "POST",
      body: JSON.stringify({ channel }),
    }),
  listQualityFlags: (status = "all") =>
    fetchJson<{ tenant_id: string; total: number; items: QualityFlagItem[] }>(`/api/quality/flags?status=${status}`),
  runQualityAudit: () =>
    fetchJson<{ status: string; new_flags_created: number }>("/api/quality/audit", { method: "POST" }),
  resolveQualityFlag: (flagId: number, resolution_note: string) =>
    fetchJson<{ status: string }>(`/api/quality/flags/${flagId}/resolve`, {
      method: "POST",
      body: JSON.stringify({ resolution_note }),
    }),

  listResearchTools: () =>
    fetchJson<{ tenant_id: string; categories: string[]; total: number; items: ToolRegistryItem[] }>("/api/research/tools"),
  discoverTools: (payload: { query: string; category: string; allow_live_github: boolean }) =>
    fetchJson<{ status: string; new_candidates: number; items: ToolRegistryItem[] }>("/api/research/discover", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  addToolEntry: (payload: Record<string, unknown>) =>
    fetchJson<{ status: string; tool: ToolRegistryItem }>("/api/research/tools", {
      method: "POST",
      body: JSON.stringify(payload),
    }),

  listApprovals: () => fetchJson<{ tenant_id: string; total: number; items: ApprovalItem[] }>("/api/approvals"),
  decideApproval: (approvalId: number, decision: "approved" | "rejected") =>
    fetchJson<{ status: string; approval: ApprovalItem }>(`/api/approvals/${approvalId}/decide`, {
      method: "POST",
      body: JSON.stringify({ decision }),
    }),
  getHostingStatus: () => fetchJson<HostingStatusResponse>("/api/hosting"),

  getHealth: () => fetchJson<HealthResponse>("/api/health"),
  pauseSystem: (reason: string) =>
    fetchJson<{ status: string }>("/api/system/pause", { method: "POST", body: JSON.stringify({ reason }) }),
  resumeSystem: () => fetchJson<{ status: string }>("/api/system/resume", { method: "POST" }),
  resolveDeadLetter: (id: number, note = "Marked resolved from console") =>
    fetchJson<{ status: string }>(`/api/dead-letters/${id}/resolve`, { method: "POST", body: JSON.stringify({ note }) }),
  retryDeadLetter: (id: number) =>
    fetchJson<{ status: string }>(`/api/dead-letters/${id}/retry`, { method: "POST" }),
  getSettings: () => fetchJson<SettingsResponse>("/api/settings"),
  patchSettings: (payload: Record<string, unknown>) =>
    fetchJson<SettingsResponse>("/api/settings", { method: "PATCH", body: JSON.stringify(payload) }),
  updateSettings: (payload: Record<string, unknown>) =>
    fetchJson<SettingsResponse>("/api/settings", { method: "PATCH", body: JSON.stringify(payload) }),
  testAlertConnection: () =>
    fetchJson<{ status: string; results: Array<{ channel: string; status: string; sent?: boolean }> }>("/api/alerts/test-connection", { method: "POST" }),
};
