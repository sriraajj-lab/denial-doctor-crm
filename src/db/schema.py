"""PostgreSQL schema definition for DenialsDoctor Console & multi-tenant readiness."""
from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Engine,
    Index,
    Integer,
    MetaData,
    Numeric,
    PrimaryKeyConstraint,
    Table,
    Text,
    UniqueConstraint,
    func,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()

DEFAULT_TENANT_ID = "denialsdoctor"
DHARMA_TENANT_ID = "dharmasolutions"

HOST_TO_TENANT: dict[str, str] = {
    "crm.denialsdoctor.com": DEFAULT_TENANT_ID,
    "denialsdoctor.localhost": DEFAULT_TENANT_ID,
    "crm.dharmasolutions.com": DHARMA_TENANT_ID,
    "dharmasolutions.localhost": DHARMA_TENANT_ID,
}

tenants = Table(
    "tenants",
    metadata,
    Column("tenant_id", Text, primary_key=True),
    Column("name", Text, nullable=False),
    Column("status", Text, nullable=False, server_default="active"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
)


def _signal_base_columns() -> list[Column]:
    return [
        Column("tenant_id", Text, nullable=False, server_default=DEFAULT_TENANT_ID),
        Column("signal_id", Text, nullable=False),
        Column("source_type", Text, nullable=False, server_default=""),
        Column("source_external_id", Text, nullable=False, server_default=""),
        Column("source_url", Text, nullable=False, server_default=""),
        Column("signal_date", Text, nullable=False, server_default=""),
        Column("quote", Text, nullable=False, server_default=""),
        Column("organisation", Text, nullable=False, server_default=""),
        Column("person", Text, nullable=False, server_default=""),
        Column("role", Text, nullable=False, server_default=""),
        Column("job_title", Text, nullable=False, server_default=""),
        Column("state", Text, nullable=False, server_default=""),
        Column("city", Text, nullable=False, server_default=""),
        Column("specialty", Text, nullable=False, server_default=""),
        Column("description_excerpt", Text, nullable=False, server_default=""),
        Column("channel_hint", Text, nullable=False, server_default=""),
        Column("collected_at", Text, nullable=False, server_default=""),
        Column("phi_risk", Text, nullable=False, server_default="false"),
    ]


signals_raw = Table(
    "signals_raw",
    metadata,
    *_signal_base_columns(),
    Column("imported_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    PrimaryKeyConstraint("tenant_id", "signal_id", name="pk_signals_raw"),
)
Index("ix_signals_raw_collected_at", signals_raw.c.tenant_id, signals_raw.c.signal_date)

signals_accepted = Table(
    "signals_accepted",
    metadata,
    *_signal_base_columns(),
    Column("gate_checked_at", Text, nullable=False, server_default=""),
    Column("imported_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    PrimaryKeyConstraint("tenant_id", "signal_id", name="pk_signals_accepted"),
)
Index("ix_signals_accepted_specialty", signals_accepted.c.tenant_id, signals_accepted.c.specialty)

signals_rejected = Table(
    "signals_rejected",
    metadata,
    Column("tenant_id", Text, nullable=False, server_default=DEFAULT_TENANT_ID),
    Column("signal_id", Text, nullable=False),
    Column("source_type", Text, nullable=False, server_default=""),
    Column("source_external_id", Text, nullable=False, server_default=""),
    Column("source_url", Text, nullable=False, server_default=""),
    Column("signal_date", Text, nullable=False, server_default=""),
    Column("quote", Text, nullable=False, server_default=""),
    Column("organisation", Text, nullable=False, server_default=""),
    Column("job_title", Text, nullable=False, server_default=""),
    Column("state", Text, nullable=False, server_default=""),
    Column("reject_code", Text, nullable=False, server_default=""),
    Column("reject_detail", Text, nullable=False, server_default=""),
    Column("checked_at", Text, nullable=False, server_default=""),
    Column("imported_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    PrimaryKeyConstraint("tenant_id", "signal_id", name="pk_signals_rejected"),
)
Index("ix_signals_rejected_code", signals_rejected.c.tenant_id, signals_rejected.c.reject_code)

billing_companies = Table(
    "billing_companies",
    metadata,
    Column("tenant_id", Text, nullable=False, server_default=DEFAULT_TENANT_ID),
    Column("signal_id", Text, nullable=False),
    Column("source_type", Text, nullable=False, server_default=""),
    Column("source_url", Text, nullable=False, server_default=""),
    Column("signal_date", Text, nullable=False, server_default=""),
    Column("organisation", Text, nullable=False, server_default=""),
    Column("job_title", Text, nullable=False, server_default=""),
    Column("state", Text, nullable=False, server_default=""),
    Column("city", Text, nullable=False, server_default=""),
    Column("quote", Text, nullable=False, server_default=""),
    Column("collected_at", Text, nullable=False, server_default=""),
    Column("imported_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    PrimaryKeyConstraint("tenant_id", "signal_id", name="pk_billing_companies"),
)

manual_signals = Table(
    "manual_signals",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False, server_default=DEFAULT_TENANT_ID),
    Column("csv_row_num", Integer, nullable=True),
    Column("source_url", Text, nullable=False, server_default=""),
    Column("signal_date", Text, nullable=False, server_default=""),
    Column("quote", Text, nullable=False, server_default=""),
    Column("organisation", Text, nullable=False, server_default=""),
    Column("person", Text, nullable=False, server_default=""),
    Column("role", Text, nullable=False, server_default=""),
    Column("notes", Text, nullable=False, server_default=""),
    Column("imported_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    UniqueConstraint("tenant_id", "csv_row_num", name="uq_manual_signals_csv_row"),
)

review_queue = Table(
    "review_queue",
    metadata,
    *_signal_base_columns(),
    Column("gate_checked_at", Text, nullable=False, server_default=""),
    Column("classification", Text, nullable=False, server_default=""),
    Column("confidence", Text, nullable=False, server_default=""),
    Column("buyer_role", Text, nullable=False, server_default=""),
    Column("pain_summary", Text, nullable=False, server_default=""),
    Column("urgency_words_found", Text, nullable=False, server_default=""),
    Column("reason", Text, nullable=False, server_default=""),
    Column("classified_at", Text, nullable=False, server_default=""),
    Column("review_status", Text, nullable=False, server_default="pending"),
    Column("reviewed_at", DateTime(timezone=True), nullable=True),
    Column("imported_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    PrimaryKeyConstraint("tenant_id", "signal_id", name="pk_review_queue"),
)


def _lead_pipeline_columns() -> list[Column]:
    return [
        Column("gate_checked_at", Text, nullable=False, server_default=""),
        Column("classification", Text, nullable=False, server_default=""),
        Column("confidence", Text, nullable=False, server_default=""),
        Column("buyer_role", Text, nullable=False, server_default=""),
        Column("pain_summary", Text, nullable=False, server_default=""),
        Column("urgency_words_found", Text, nullable=False, server_default=""),
        Column("classify_reason", Text, nullable=False, server_default=""),
        Column("npi", Text, nullable=False, server_default=""),
        Column("npi_org_name", Text, nullable=False, server_default=""),
        Column("taxonomy_description", Text, nullable=False, server_default=""),
        Column("authorized_official_name", Text, nullable=False, server_default=""),
        Column("authorized_official_title", Text, nullable=False, server_default=""),
        Column("npi_phone", Text, nullable=False, server_default=""),
        Column("npi_city", Text, nullable=False, server_default=""),
        Column("npi_state", Text, nullable=False, server_default=""),
        Column("npi_all_cities", Text, nullable=False, server_default=""),
        Column("npi_all_states", Text, nullable=False, server_default=""),
        Column("npi_location_count", Text, nullable=False, server_default=""),
        Column("npi_last_updated", Text, nullable=False, server_default=""),
        Column("npi_match_score", Text, nullable=False, server_default=""),
        Column("website", Text, nullable=False, server_default=""),
        Column("website_source", Text, nullable=False, server_default=""),
        Column("enterprise_markers", Text, nullable=False, server_default=""),
        Column("resolve_note", Text, nullable=False, server_default=""),
        Column("published_emails", Text, nullable=False, server_default=""),
        Column("contact_name", Text, nullable=False, server_default=""),
        Column("contact_title", Text, nullable=False, server_default=""),
        Column("contact_form_url", Text, nullable=False, server_default=""),
        Column("phone", Text, nullable=False, server_default=""),
        Column("phone_note", Text, nullable=False, server_default=""),
        Column("email", Text, nullable=False, server_default=""),
        Column("email_verdict", Text, nullable=False, server_default=""),
        Column("verifier_raw", Text, nullable=False, server_default=""),
        Column("score", Text, nullable=False, server_default=""),
        Column("band", Text, nullable=False, server_default=""),
        Column("score_reasons", Text, nullable=False, server_default=""),
        Column("signal_strength", Text, nullable=False, server_default=""),
        Column("eligibility_tier", Text, nullable=False, server_default=""),
        Column("eligibility_reason", Text, nullable=False, server_default=""),
        Column("selected", Text, nullable=False, server_default="false"),
        Column("route", Text, nullable=False, server_default=""),
        Column("angle", Text, nullable=False, server_default=""),
        Column("draft_ref", Text, nullable=False, server_default=""),
    ]


leads = Table(
    "leads",
    metadata,
    *_signal_base_columns(),
    *_lead_pipeline_columns(),
    # Console operational fields used by Screens 2-5 and daily call-list selection
    Column("score_num", Integer, nullable=False, server_default="0"),
    Column("stage", Text, nullable=False, server_default="new"),
    Column("next_action", Text, nullable=False, server_default=""),
    Column("next_action_date", DateTime(timezone=True), nullable=True),
    Column("last_called_at", DateTime(timezone=True), nullable=True),
    Column("callback_due_at", DateTime(timezone=True), nullable=True),
    Column("suppressed", Boolean, nullable=False, server_default="false"),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    Column("enrichment_status", Text, nullable=False, server_default=""),
    Column("contactability_score", Integer, nullable=False, server_default="0"),
    Column("assigned_employee", Text, nullable=False, server_default=""),
    Column("confidence_level", Text, nullable=False, server_default=""),
    Column("social_profiles_json", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("company_size", Text, nullable=False, server_default=""),
    Column("location_confidence", Text, nullable=False, server_default=""),
    Column("lead_notes", Text, nullable=False, server_default=""),
    Column("source_evidence_extra", Text, nullable=False, server_default=""),
    Column("icp_match_reason", Text, nullable=False, server_default=""),
    PrimaryKeyConstraint("tenant_id", "signal_id", name="pk_leads"),
)
Index("ix_leads_tier_score", leads.c.tenant_id, leads.c.eligibility_tier, leads.c.score_num)
Index("ix_leads_selected", leads.c.tenant_id, leads.c.selected)

research_queue = Table(
    "research_queue",
    metadata,
    *_signal_base_columns(),
    *_lead_pipeline_columns(),
    Column("imported_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    PrimaryKeyConstraint("tenant_id", "signal_id", name="pk_research_queue"),
)

rejected_suppressed = Table(
    "rejected_suppressed",
    metadata,
    Column("tenant_id", Text, nullable=False, server_default=DEFAULT_TENANT_ID),
    Column("signal_id", Text, nullable=False),
    Column("organisation", Text, nullable=False, server_default=""),
    Column("state", Text, nullable=False, server_default=""),
    Column("city", Text, nullable=False, server_default=""),
    Column("npi", Text, nullable=False, server_default=""),
    Column("npi_org_name", Text, nullable=False, server_default=""),
    Column("website", Text, nullable=False, server_default=""),
    Column("eligibility_tier", Text, nullable=False, server_default=""),
    Column("reason", Text, nullable=False, server_default=""),
    Column("checked_at", Text, nullable=False, server_default=""),
    Column("imported_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    PrimaryKeyConstraint("tenant_id", "signal_id", name="pk_rejected_suppressed"),
)

outreach_log = Table(
    "outreach_log",
    metadata,
    Column("tenant_id", Text, nullable=False, server_default=DEFAULT_TENANT_ID),
    Column("signal_id", Text, nullable=False),
    Column("organisation", Text, nullable=False, server_default=""),
    Column("specialty", Text, nullable=False, server_default=""),
    Column("state", Text, nullable=False, server_default=""),
    Column("signal_type", Text, nullable=False, server_default=""),
    Column("signal_date", Text, nullable=False, server_default=""),
    Column("score", Text, nullable=False, server_default=""),
    Column("potential", Text, nullable=False, server_default=""),
    Column("route", Text, nullable=False, server_default=""),
    Column("angle", Text, nullable=False, server_default=""),
    Column("contact_name", Text, nullable=False, server_default=""),
    Column("email", Text, nullable=False, server_default=""),
    Column("email_verdict", Text, nullable=False, server_default=""),
    Column("phone", Text, nullable=False, server_default=""),
    Column("draft_ref", Text, nullable=False, server_default=""),
    # Exact human-entered (H) tracker columns from outreach_log.csv
    Column("sent_at_h", Text, nullable=False, server_default=""),
    Column("channel_used_h", Text, nullable=False, server_default=""),
    Column("call_attempts_h", Text, nullable=False, server_default=""),
    Column("call_outcome_h", Text, nullable=False, server_default=""),
    Column("reply_at_h", Text, nullable=False, server_default=""),
    Column("reply_class_h", Text, nullable=False, server_default=""),
    Column("meeting_booked_h", Text, nullable=False, server_default=""),
    Column("human_minutes_spent_h", Text, nullable=False, server_default=""),
    Column("notes_h", Text, nullable=False, server_default=""),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    PrimaryKeyConstraint("tenant_id", "signal_id", name="pk_outreach_log"),
)

call_sheet = Table(
    "call_sheet",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False, server_default=DEFAULT_TENANT_ID),
    Column("list_name", Text, nullable=False, server_default="sprint20"),
    Column("list_date", Text, nullable=False, server_default=""),
    Column("row_order", Integer, nullable=False, server_default="0"),
    Column("signal_id", Text, nullable=False, server_default=""),
    Column("organisation", Text, nullable=False, server_default=""),
    Column("specialty", Text, nullable=False, server_default=""),
    Column("city", Text, nullable=False, server_default=""),
    Column("state", Text, nullable=False, server_default=""),
    Column("timezone", Text, nullable=False, server_default=""),
    Column("best_local_call_window_ist", Text, nullable=False, server_default=""),
    Column("phone", Text, nullable=False, server_default=""),
    Column("named_contact", Text, nullable=False, server_default=""),
    Column("signal_job_title", Text, nullable=False, server_default=""),
    Column("signal_strength", Text, nullable=False, server_default=""),
    Column("signal_type", Text, nullable=False, server_default=""),
    Column("signal_date", Text, nullable=False, server_default=""),
    Column("verbatim_signal_quote", Text, nullable=False, server_default=""),
    Column("tier", Text, nullable=False, server_default=""),
    Column("score", Text, nullable=False, server_default=""),
    Column("angle", Text, nullable=False, server_default=""),
    Column("opener_text", Text, nullable=False, server_default=""),
    Column("is_active", Boolean, nullable=False, server_default="true"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    UniqueConstraint("tenant_id", "list_name", "list_date", "row_order", name="uq_call_sheet_slot"),
)
Index("ix_call_sheet_active", call_sheet.c.tenant_id, call_sheet.c.list_name, call_sheet.c.is_active)

pipeline_errors = Table(
    "pipeline_errors",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False, server_default=DEFAULT_TENANT_ID),
    Column("csv_row_num", Integer, nullable=True),
    Column("timestamp", Text, nullable=False, server_default=""),
    Column("stage", Text, nullable=False, server_default=""),
    Column("source", Text, nullable=False, server_default=""),
    Column("item_id", Text, nullable=False, server_default=""),
    Column("error_type", Text, nullable=False, server_default=""),
    Column("detail", Text, nullable=False, server_default=""),
    Column("imported_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    UniqueConstraint("tenant_id", "csv_row_num", name="uq_pipeline_errors_csv_row"),
)

legacy_run_log = Table(
    "legacy_run_log",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False, server_default=DEFAULT_TENANT_ID),
    Column("csv_row_num", Integer, nullable=True),
    Column("timestamp", Text, nullable=False, server_default=""),
    Column("component", Text, nullable=False, server_default=""),
    Column("status", Text, nullable=False, server_default=""),
    Column("rows_in", Integer, nullable=False, server_default="0"),
    Column("rows_out", Integer, nullable=False, server_default="0"),
    Column("error", Text, nullable=False, server_default=""),
    Column("notes", Text, nullable=False, server_default=""),
    Column("imported_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    UniqueConstraint("tenant_id", "csv_row_num", name="uq_legacy_run_log_csv_row"),
)

# Section 1.2 core observability & runtime tables
workflow_runs = Table(
    "workflow_runs",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False, server_default=DEFAULT_TENANT_ID),
    Column("job_name", Text, nullable=False),
    Column("stage", Text, nullable=False),
    Column("trigger_type", Text, nullable=False, server_default="scheduled"),
    Column("started_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    Column("finished_at", DateTime(timezone=True), nullable=True),
    Column("duration_ms", Integer, nullable=True),
    Column("input_count", Integer, nullable=False, server_default="0"),
    Column("success_count", Integer, nullable=False, server_default="0"),
    Column("failure_count", Integer, nullable=False, server_default="0"),
    Column("status", Text, nullable=False, server_default="running"),
    Column("summary_json", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("error_message", Text, nullable=False, server_default=""),
)
Index("ix_workflow_runs_job_started", workflow_runs.c.tenant_id, workflow_runs.c.job_name, workflow_runs.c.started_at)

dead_letters = Table(
    "dead_letters",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False, server_default=DEFAULT_TENANT_ID),
    Column("workflow_run_id", BigInteger, nullable=True),
    Column("job_name", Text, nullable=False),
    Column("stage", Text, nullable=False),
    Column("source", Text, nullable=False, server_default=""),
    Column("item_id", Text, nullable=False, server_default=""),
    Column("error_type", Text, nullable=False, server_default="error"),
    Column("error_message", Text, nullable=False, server_default=""),
    Column("payload_json", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("retry_count", Integer, nullable=False, server_default="0"),
    Column("max_retries", Integer, nullable=False, server_default="3"),
    Column("status", Text, nullable=False, server_default="pending"),
    Column("dedupe_key", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    Column("resolved_at", DateTime(timezone=True), nullable=True),
    Column("resolution_note", Text, nullable=False, server_default=""),
    UniqueConstraint("tenant_id", "dedupe_key", name="uq_dead_letters_dedupe"),
)
Index("ix_dead_letters_status", dead_letters.c.tenant_id, dead_letters.c.status, dead_letters.c.created_at)

lead_events = Table(
    "lead_events",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False, server_default=DEFAULT_TENANT_ID),
    Column("signal_id", Text, nullable=False),
    Column("event_type", Text, nullable=False),
    Column("event_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    Column("summary", Text, nullable=False, server_default=""),
    Column("details_json", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("event_key", Text, nullable=False),
    UniqueConstraint("tenant_id", "event_key", name="uq_lead_events_key"),
)
Index("ix_lead_events_signal", lead_events.c.tenant_id, lead_events.c.signal_id, lead_events.c.event_at)

notifications_log = Table(
    "notifications_log",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False, server_default=DEFAULT_TENANT_ID),
    Column("alert_key", Text, nullable=False),
    Column("channel", Text, nullable=False),
    Column("recipient", Text, nullable=False, server_default=""),
    Column("subject", Text, nullable=False, server_default=""),
    Column("body", Text, nullable=False, server_default=""),
    Column("status", Text, nullable=False, server_default="pending"),
    Column("sent_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    Column("error_message", Text, nullable=False, server_default=""),
)
Index("ix_notifications_alert_key", notifications_log.c.tenant_id, notifications_log.c.alert_key, notifications_log.c.sent_at)

app_settings = Table(
    "app_settings",
    metadata,
    Column("tenant_id", Text, nullable=False, server_default=DEFAULT_TENANT_ID),
    Column("key", Text, nullable=False),
    Column("value_json", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    PrimaryKeyConstraint("tenant_id", "key", name="pk_app_settings"),
)

# ---------------------------------------------------------------------------
# Manual-First Multi-Profile AI Sales CRM Tables
# ---------------------------------------------------------------------------

business_profiles = Table(
    "business_profiles",
    metadata,
    Column("tenant_id", Text, primary_key=True),
    Column("subdomain", Text, nullable=False, unique=True),
    Column("status", Text, nullable=False, server_default="needs_business_info"),
    Column("business_name", Text, nullable=False, server_default=""),
    Column("website_url", Text, nullable=False, server_default=""),
    Column("offer", Text, nullable=False, server_default=""),
    Column("services", Text, nullable=False, server_default=""),
    Column("target_customers", Text, nullable=False, server_default=""),
    Column("buyer_titles", Text, nullable=False, server_default=""),
    Column("geography", Text, nullable=False, server_default=""),
    Column("industries", Text, nullable=False, server_default=""),
    Column("exclusions", Text, nullable=False, server_default=""),
    Column("proof_case_studies", Text, nullable=False, server_default=""),
    Column("pricing_model", Text, nullable=False, server_default=""),
    Column("tone", Text, nullable=False, server_default=""),
    Column("compliance_notes", Text, nullable=False, server_default=""),
    Column("outreach_angles", Text, nullable=False, server_default=""),
    Column("owner_notes", Text, nullable=False, server_default=""),
    Column("icp_rules_json", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("icp_version", Integer, nullable=False, server_default="1"),
    Column("logo_url", Text, nullable=False, server_default=""),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
)

crm_users = Table(
    "crm_users",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("email", Text, nullable=False, unique=True),
    Column("full_name", Text, nullable=False, server_default=""),
    Column("role", Text, nullable=False, server_default="employee"),
    Column("allowed_tenants_json", JSONB, nullable=False, server_default=text("'[]'::jsonb")),
    Column("password_hash", Text, nullable=False),
    Column("is_active", Boolean, nullable=False, server_default="true"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    Column("last_login_at", DateTime(timezone=True), nullable=True),
)

crm_sessions = Table(
    "crm_sessions",
    metadata,
    Column("session_id", Text, primary_key=True),
    Column("user_id", BigInteger, nullable=False),
    Column("csrf_token", Text, nullable=False),
    Column("issued_host", Text, nullable=False, server_default=""),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
)
Index("ix_crm_sessions_user", crm_sessions.c.user_id, crm_sessions.c.expires_at)

login_attempts = Table(
    "login_attempts",
    metadata,
    Column("attempt_key", Text, primary_key=True),
    Column("fail_count", Integer, nullable=False, server_default="0"),
    Column("window_started_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    Column("locked_until", DateTime(timezone=True), nullable=True),
)

profile_documents = Table(
    "profile_documents",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False),
    Column("filename", Text, nullable=False),
    Column("stored_path", Text, nullable=False),
    Column("file_ext", Text, nullable=False, server_default=""),
    Column("mime_type", Text, nullable=False, server_default=""),
    Column("file_size", BigInteger, nullable=False, server_default="0"),
    Column("doc_category", Text, nullable=False, server_default="other"),
    Column("extracted_text", Text, nullable=False, server_default=""),
    Column("sha256", Text, nullable=False, server_default=""),
    Column("uploaded_by", Text, nullable=False, server_default=""),
    Column("notes", Text, nullable=False, server_default=""),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
)
Index("ix_profile_documents_tenant", profile_documents.c.tenant_id, profile_documents.c.created_at)

document_claims = Table(
    "document_claims",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False),
    Column("document_id", BigInteger, nullable=False),
    Column("claim_type", Text, nullable=False, server_default="icp"),
    Column("claim_text", Text, nullable=False),
    Column("source_excerpt", Text, nullable=False, server_default=""),
    Column("source_locator", Text, nullable=False, server_default=""),
    Column("approved", Boolean, nullable=False, server_default="false"),
    Column("approved_by", Text, nullable=False, server_default=""),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
)
Index("ix_document_claims_doc", document_claims.c.tenant_id, document_claims.c.document_id)

outreach_tasks = Table(
    "outreach_tasks",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False),
    Column("signal_id", Text, nullable=False, server_default=""),
    Column("task_type", Text, nullable=False, server_default="call"),
    Column("why_now", Text, nullable=False, server_default=""),
    Column("suggested_action", Text, nullable=False, server_default=""),
    Column("script_draft", Text, nullable=False, server_default=""),
    Column("assigned_to", Text, nullable=False, server_default=""),
    Column("due_at", DateTime(timezone=True), nullable=True),
    Column("priority", Text, nullable=False, server_default="medium"),
    Column("status", Text, nullable=False, server_default="pending"),
    Column("outcome", Text, nullable=False, server_default=""),
    Column("completed_by", Text, nullable=False, server_default=""),
    Column("completed_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
)
Index("ix_outreach_tasks_queue", outreach_tasks.c.tenant_id, outreach_tasks.c.status, outreach_tasks.c.task_type)

manual_email_logs = Table(
    "manual_email_logs",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False),
    Column("signal_id", Text, nullable=False),
    Column("contact_name", Text, nullable=False, server_default=""),
    Column("contact_email", Text, nullable=False, server_default=""),
    Column("email_type", Text, nullable=False, server_default="first_email"),
    Column("subject", Text, nullable=False, server_default=""),
    Column("message_or_template", Text, nullable=False, server_default=""),
    Column("sent_by", Text, nullable=False, server_default=""),
    Column("sent_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    Column("outcome", Text, nullable=False, server_default="sent"),
    Column("reply_text", Text, nullable=False, server_default=""),
    Column("sentiment", Text, nullable=False, server_default=""),
    Column("next_step", Text, nullable=False, server_default=""),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
)
Index("ix_manual_email_logs_lead", manual_email_logs.c.tenant_id, manual_email_logs.c.signal_id, manual_email_logs.c.sent_at)

manual_call_logs = Table(
    "manual_call_logs",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False),
    Column("signal_id", Text, nullable=False),
    Column("number_called", Text, nullable=False, server_default=""),
    Column("called_by", Text, nullable=False, server_default=""),
    Column("called_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    Column("outcome", Text, nullable=False),
    Column("contact_name", Text, nullable=False, server_default=""),
    Column("contact_role", Text, nullable=False, server_default=""),
    Column("notes", Text, nullable=False, server_default=""),
    Column("callback_date", Text, nullable=False, server_default=""),
    Column("owner_takeover_needed", Boolean, nullable=False, server_default="false"),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
)
Index("ix_manual_call_logs_lead", manual_call_logs.c.tenant_id, manual_call_logs.c.signal_id, manual_call_logs.c.called_at)

manual_social_logs = Table(
    "manual_social_logs",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False),
    Column("signal_id", Text, nullable=False),
    Column("platform", Text, nullable=False),
    Column("profile_url", Text, nullable=False, server_default=""),
    Column("action", Text, nullable=False),
    Column("message_or_template", Text, nullable=False, server_default=""),
    Column("done_by", Text, nullable=False, server_default=""),
    Column("action_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    Column("outcome", Text, nullable=False, server_default="no_response"),
    Column("reply_text", Text, nullable=False, server_default=""),
    Column("next_step", Text, nullable=False, server_default=""),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
)
Index("ix_manual_social_logs_lead", manual_social_logs.c.tenant_id, manual_social_logs.c.signal_id, manual_social_logs.c.action_at)

opportunities = Table(
    "opportunities",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False),
    Column("signal_id", Text, nullable=False),
    Column("lead_name", Text, nullable=False, server_default=""),
    Column("contact_name", Text, nullable=False, server_default=""),
    Column("contact_role", Text, nullable=False, server_default=""),
    Column("contact_email", Text, nullable=False, server_default=""),
    Column("contact_phone", Text, nullable=False, server_default=""),
    Column("source_channel", Text, nullable=False, server_default="phone"),
    Column("trigger_type", Text, nullable=False, server_default=""),
    Column("evidence_text", Text, nullable=False, server_default=""),
    Column("owner_action_needed", Text, nullable=False, server_default=""),
    Column("due_date", Text, nullable=False, server_default=""),
    Column("stage", Text, nullable=False, server_default="new"),
    Column("value_estimate", Text, nullable=False, server_default=""),
    Column("notes", Text, nullable=False, server_default=""),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
)
Index("ix_opportunities_tenant_stage", opportunities.c.tenant_id, opportunities.c.stage, opportunities.c.signal_id)

quality_flags = Table(
    "quality_flags",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False),
    Column("entity_type", Text, nullable=False, server_default=""),
    Column("entity_id", Text, nullable=False, server_default=""),
    Column("employee_name", Text, nullable=False, server_default=""),
    Column("flag_code", Text, nullable=False),
    Column("severity", Text, nullable=False, server_default="medium"),
    Column("description", Text, nullable=False, server_default=""),
    Column("status", Text, nullable=False, server_default="open"),
    Column("resolution_note", Text, nullable=False, server_default=""),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    Column("resolved_at", DateTime(timezone=True), nullable=True),
)
Index("ix_quality_flags_tenant_status", quality_flags.c.tenant_id, quality_flags.c.status, quality_flags.c.created_at)

tool_registry = Table(
    "tool_registry",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("category", Text, nullable=False, server_default=""),
    Column("source_url", Text, nullable=False, server_default=""),
    Column("classification", Text, nullable=False, server_default="test_later"),
    Column("gap_filled", Text, nullable=False, server_default=""),
    Column("duplicates_current", Text, nullable=False, server_default=""),
    Column("setup_cost", Text, nullable=False, server_default="$0"),
    Column("monthly_cost", Text, nullable=False, server_default="$0"),
    Column("maintenance_risk", Text, nullable=False, server_default="low"),
    Column("compliance_risk", Text, nullable=False, server_default="low"),
    Column("expected_improvement", Text, nullable=False, server_default=""),
    Column("approval_status", Text, nullable=False, server_default="not_requested"),
    Column("notes", Text, nullable=False, server_default=""),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
)
Index("ix_tool_registry_tenant", tool_registry.c.tenant_id, tool_registry.c.classification)

approval_requests = Table(
    "approval_requests",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False),
    Column("request_type", Text, nullable=False),
    Column("title", Text, nullable=False),
    Column("summary", Text, nullable=False, server_default=""),
    Column("payload_json", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("requested_by", Text, nullable=False, server_default=""),
    Column("status", Text, nullable=False, server_default="pending"),
    Column("reviewed_by", Text, nullable=False, server_default=""),
    Column("reviewed_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
)
Index("ix_approval_requests_tenant_status", approval_requests.c.tenant_id, approval_requests.c.status, approval_requests.c.created_at)

daily_reports = Table(
    "daily_reports",
    metadata,
    Column("id", BigInteger, primary_key=True, autoincrement=True),
    Column("tenant_id", Text, nullable=False),
    Column("report_date", Text, nullable=False),
    Column("scope", Text, nullable=False, server_default="profile"),
    Column("metrics_json", JSONB, nullable=False, server_default=text("'{}'::jsonb")),
    Column("narrative_summary", Text, nullable=False, server_default=""),
    Column("tomorrow_plan", Text, nullable=False, server_default=""),
    Column("delivered_email", Boolean, nullable=False, server_default="false"),
    Column("delivered_telegram", Boolean, nullable=False, server_default="false"),
    Column("generated_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    UniqueConstraint("tenant_id", "report_date", "scope", name="uq_daily_reports_date_scope"),
)

source_quotas = Table(
    "source_quotas",
    metadata,
    Column("tenant_id", Text, nullable=False, server_default=DEFAULT_TENANT_ID),
    Column("source_name", Text, nullable=False),
    Column("period_date", Text, nullable=False),
    Column("calls_used", Integer, nullable=False, server_default="0"),
    Column("calls_limit", Integer, nullable=False, server_default="0"),
    Column("tokens_used", Integer, nullable=False, server_default="0"),
    Column("spend_usd", Numeric(10, 4), nullable=False, server_default="0"),
    Column("status", Text, nullable=False, server_default="ok"),
    Column("last_error", Text, nullable=False, server_default=""),
    Column("updated_at", DateTime(timezone=True), nullable=False, server_default=text("NOW()")),
    PrimaryKeyConstraint("tenant_id", "source_name", "period_date", name="pk_source_quotas"),
)


def create_schema(engine: Engine) -> None:
    """Create all PostgreSQL tables and seed the DenialsDoctor & Dharma Solutions profiles."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    metadata.create_all(engine)
    with engine.begin() as conn:
        for tbl_name in ("leads", "research_queue", "call_sheet"):
            conn.execute(text(f"ALTER TABLE {tbl_name} ADD COLUMN IF NOT EXISTS signal_strength TEXT NOT NULL DEFAULT ''"))
            conn.execute(text(f"ALTER TABLE {tbl_name} ALTER COLUMN signal_strength SET DEFAULT ''"))
        lead_crm_alters = (
            "ALTER TABLE leads ADD COLUMN IF NOT EXISTS enrichment_status TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE leads ADD COLUMN IF NOT EXISTS contactability_score INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE leads ADD COLUMN IF NOT EXISTS assigned_employee TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE leads ADD COLUMN IF NOT EXISTS confidence_level TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE leads ADD COLUMN IF NOT EXISTS social_profiles_json JSONB NOT NULL DEFAULT '{}'::jsonb",
            "ALTER TABLE leads ADD COLUMN IF NOT EXISTS company_size TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE leads ADD COLUMN IF NOT EXISTS location_confidence TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE leads ADD COLUMN IF NOT EXISTS lead_notes TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE leads ADD COLUMN IF NOT EXISTS source_evidence_extra TEXT NOT NULL DEFAULT ''",
            "ALTER TABLE leads ADD COLUMN IF NOT EXISTS icp_match_reason TEXT NOT NULL DEFAULT ''",
        )
        for ddl in lead_crm_alters:
            conn.execute(text(ddl))

        conn.execute(
            pg_insert(tenants)
            .values(tenant_id=DEFAULT_TENANT_ID, name="DenialsDoctor", status="active")
            .on_conflict_do_nothing(index_elements=["tenant_id"])
        )
        conn.execute(
            pg_insert(tenants)
            .values(tenant_id=DHARMA_TENANT_ID, name="Dharma Solutions", status="needs_business_info")
            .on_conflict_do_nothing(index_elements=["tenant_id"])
        )

        # Seed Business Profiles (DenialsDoctor = active manual CRM; Dharma Solutions = blank needs_business_info)
        conn.execute(
            pg_insert(business_profiles)
            .values(
                tenant_id=DEFAULT_TENANT_ID,
                subdomain="crm.denialsdoctor.com",
                status="active",
                business_name="DenialsDoctor",
                website_url="https://denialsdoctor.com",
                offer="Contingency-based medical insurance denial recovery and AR follow-up for independent specialty practices (nothing recovered, nothing owed).",
                services="Insurance denial rework, payer appeals, aging AR cleanup, upstream eligibility and prior-authorization root-cause fixes",
                target_customers="Independent physician-owned practices in OB-GYN, Pain Management, and Internal Medicine across the US",
                buyer_titles="Owner Physician, Practice Administrator, Billing Manager, Revenue Cycle Director, Office Manager",
                geography="United States",
                industries="Healthcare, Independent Outpatient Medical Practices",
                exclusions="Hospitals, large health systems, academic medical centers, >50 providers, >15 locations, FQHCs, ASCs, billing agencies, staffing firms",
                proof_case_studies="Recovers aged denied claims on contingency without upfront fees while eliminating repeat payer rejections.",
                pricing_model="Performance contingency percentage of recovered denied claims",
                tone="Calm, direct, clinical-operations, zero hype, respectful of front-desk and billing staff",
                compliance_notes="Zero PHI handling outside covered agreements; no guessed emails; manual outreach only; CAN-SPAM postal footer required.",
                outreach_angles="Angle A: Open billing/AR hiring need shows denied claims stacking up right now.\nAngle B: Repeat payer denials start upstream in eligibility, prior auth, coding, or timely filing.",
                owner_notes="Active manual CRM. Sprint 20 phone queue live; automated sending permanently off.",
                icp_rules_json={
                    "specialties": ["obgyn", "pain_management", "internal_medicine"],
                    "max_providers": 50,
                    "max_locations": 15,
                    "automation_enabled": False,
                },
            )
            .on_conflict_do_nothing(index_elements=["tenant_id"])
        )
        conn.execute(
            pg_insert(business_profiles)
            .values(
                tenant_id=DHARMA_TENANT_ID,
                subdomain="crm.dharmasolutions.com",
                status="needs_business_info",
                business_name="Dharma Solutions",
                website_url="https://dharmasolutions.com",
                offer="",
                services="",
                target_customers="",
                buyer_titles="",
                geography="",
                industries="",
                exclusions="",
                proof_case_studies="",
                pricing_model="",
                tone="",
                compliance_notes="",
                outreach_angles="",
                owner_notes="Dharma Solutions needs business information before lead generation can begin.",
                icp_rules_json={"automation_enabled": False},
            )
            .on_conflict_do_nothing(index_elements=["tenant_id"])
        )

        # Backfill enrichment_status and confidence_level cleanly on existing DenialsDoctor rows where blank
        conn.execute(
            text(
                """
                UPDATE leads
                SET enrichment_status = CASE
                        WHEN eligibility_tier IN ('A', 'B', 'C') AND (quote <> '' OR source_url <> '') THEN 'verified'
                        ELSE 'needs_research'
                    END,
                    confidence_level = CASE
                        WHEN eligibility_tier = 'A' THEN 'high'
                        WHEN eligibility_tier IN ('B', 'C') THEN 'medium'
                        ELSE 'low'
                    END,
                    contactability_score = CASE
                        WHEN phone <> '' AND email_verdict = 'valid' THEN 95
                        WHEN phone <> '' AND website <> '' THEN 80
                        WHEN phone <> '' OR website <> '' THEN 65
                        ELSE 20
                    END
                WHERE enrichment_status = ''
                """
            )
        )

        # Seed initial Tool Intelligence Registry items for DenialsDoctor cleanly (idempotent)
        existing_tools = conn.execute(select(func.count()).select_from(tool_registry).where(tool_registry.c.tenant_id == DEFAULT_TENANT_ID)).scalar() or 0
        if int(existing_tools) == 0:
            conn.execute(
                tool_registry.insert(),
                [
                    {
                        "tenant_id": DEFAULT_TENANT_ID,
                        "name": "NPPES NPI Registry API v2.1",
                        "category": "public_datasets",
                        "source_url": "https://npiregistry.cms.hhs.gov/api/",
                        "classification": "adopt_now",
                        "gap_filled": "Authoritative legal practice name, taxonomy, location count, and office phone lookup",
                        "duplicates_current": "None (primary resolver source)",
                        "setup_cost": "$0",
                        "monthly_cost": "$0",
                        "maintenance_risk": "low",
                        "compliance_risk": "low",
                        "expected_improvement": "Baseline clinical verification for Tier A/B practices",
                        "approval_status": "approved",
                        "notes": "Free CMS government public API.",
                    },
                    {
                        "tenant_id": DEFAULT_TENANT_ID,
                        "name": "python-jobspy (Indeed adapter)",
                        "category": "open_source_scraping_tools",
                        "source_url": "https://github.com/speedyapply/JobSpy",
                        "classification": "adopt_now",
                        "gap_filled": "Direct clinic hiring signals for medical billers and prior-auth roles",
                        "duplicates_current": "Complements Adzuna API with broader US coverage",
                        "setup_cost": "$0",
                        "monthly_cost": "$0",
                        "maintenance_risk": "medium",
                        "compliance_risk": "medium",
                        "expected_improvement": "Primary signal volume source",
                        "approval_status": "approved",
                        "notes": "Google site disabled due to 0-row rate limits; Indeed active within daily cap.",
                    },
                    {
                        "tenant_id": DEFAULT_TENANT_ID,
                        "name": "Reacher Self-Hosted Email Verifier",
                        "category": "email_verification_tools",
                        "source_url": "https://github.com/reacherhq/check-if-email-exists",
                        "classification": "test_later",
                        "gap_filled": "SMTP mailbox verification without paid API",
                        "duplicates_current": "Partial overlap with ZeroBounce/MillionVerifier",
                        "setup_cost": "$0",
                        "monthly_cost": "$0 (VPS)",
                        "maintenance_risk": "medium",
                        "compliance_risk": "low",
                        "expected_improvement": "Unlocks email verification once hosted on clean non-residential VPS IP with port 25",
                        "approval_status": "pending",
                        "notes": "Blocked on current residential ISP IP; re-evaluate on VPS.",
                    },
                ],
            )

        for target_tid, paused_default in ((DEFAULT_TENANT_ID, False), (DHARMA_TENANT_ID, True)):
            default_settings = [
                ("morning_digest_enabled", {"enabled": False}),
                ("global_paused", {"paused": paused_default, "reason": "Needs business information before lead generation can begin." if paused_default else ""}),
                ("client_stop_limit", {"limit": 2}),
                ("call_list_daily_cap", {"cap": 15}),
                ("call_cooldown_days", {"days": 14}),
                ("daily_list_active", {"active": False}),
                ("adzuna_daily_call_cap", {"cap": 26}),
                ("jobspy_daily_query_cap", {"cap": 208}),
                ("automation_enabled", {"enabled": False}),
                ("email_channel_state", {"status": "manual_only", "reason": "Manual email logging enabled; automatic sending permanently off."}),
            ]
            for k, val in default_settings:
                conn.execute(
                    pg_insert(app_settings)
                    .values(tenant_id=target_tid, key=k, value_json=val)
                    .on_conflict_do_nothing(index_elements=["tenant_id", "key"])
                )
