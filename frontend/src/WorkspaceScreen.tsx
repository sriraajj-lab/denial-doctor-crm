import { useEffect, useRef, useState } from "react";
import { api, type WorkspaceResponse } from "./api";

interface WorkspaceScreenProps {
  onNavigateUrl: (path: string) => void;
  onOpenLead: (signalId: string) => void;
  onToast: (msg: string) => void;
}

const WORKSPACE_TABS: Array<{ key: string; label: string }> = [
  { key: "call", label: "Call tasks" },
  { key: "email", label: "Email tasks" },
  { key: "social", label: "Social tasks" },
  { key: "research", label: "Research tasks" },
  { key: "follow_up", label: "Follow-up tasks" },
  { key: "owner_review", label: "Owner review" },
];

type LoggerModalKind = null | "email" | "call" | "social" | "new_task" | "complete_task";

export function WorkspaceScreen({ onNavigateUrl, onOpenLead, onToast }: WorkspaceScreenProps) {
  const [tab, setTab] = useState("call");
  const [data, setData] = useState<WorkspaceResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [modalKind, setModalKind] = useState<LoggerModalKind>(null);
  const [saving, setSaving] = useState(false);

  // Common lead selection
  const [selLeadId, setSelLeadId] = useState("");
  const [completeTaskId, setCompleteTaskId] = useState<number>(0);
  const [taskOutcome, setTaskOutcome] = useState("");

  // Email log fields
  const [emailContactName, setEmailContactName] = useState("");
  const [emailAddr, setEmailAddr] = useState("");
  const [emailType, setEmailType] = useState("first_email");
  const [emailSubject, setEmailSubject] = useState("");
  const [emailBody, setEmailBody] = useState("");
  const [emailOutcome, setEmailOutcome] = useState("sent");
  const [emailReplyText, setEmailReplyText] = useState("");
  const [emailSentiment, setEmailSentiment] = useState("");
  const [emailNextStep, setEmailNextStep] = useState("");

  // Call log fields
  const [callPhone, setCallPhone] = useState("");
  const [callOutcome, setCallOutcome] = useState("no_answer");
  const [callContactName, setCallContactName] = useState("");
  const [callContactRole, setCallContactRole] = useState("");
  const [callNotes, setCallNotes] = useState("");
  const [callCbDate, setCallCbDate] = useState("");
  const [callTakeover, setCallTakeover] = useState(false);

  // Social log fields
  const [socPlatform, setSocPlatform] = useState("LinkedIn");
  const [socUrl, setSocUrl] = useState("");
  const [socAction, setSocAction] = useState("viewed_profile");
  const [socMsg, setSocMsg] = useState("");
  const [socOutcome, setSocOutcome] = useState("no_response");
  const [socReply, setSocReply] = useState("");
  const [socNextStep, setSocNextStep] = useState("");

  // New task fields
  const [newTaskType, setNewTaskType] = useState("call");
  const [newTaskAction, setNewTaskAction] = useState("Place manual intro call");
  const [newTaskWhy, setNewTaskWhy] = useState("");
  const [newTaskAssignee, setNewTaskAssignee] = useState("");
  const [newTaskPriority, setNewTaskPriority] = useState("medium");

  const dialogRef = useRef<HTMLDialogElement>(null);

  async function refresh(targetTab = tab) {
    setLoading(true);
    setError("");
    try {
      const res = await api.getWorkspace(targetTab);
      setData(res);
      if (!selLeadId && res.lead_options.length > 0) {
        setSelLeadId(res.lead_options[0].signal_id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load workspace.");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void refresh(tab);
  }, [tab]);

  useEffect(() => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    if (modalKind && !dlg.open) dlg.showModal();
    if (!modalKind && dlg.open) dlg.close();
  }, [modalKind]);

  function openLoggerForLead(kind: LoggerModalKind, signalId?: string) {
    const targetId = signalId || selLeadId || data?.lead_options?.[0]?.signal_id || "";
    setSelLeadId(targetId);
    const opt = data?.lead_options.find((o) => o.signal_id === targetId);
    if (kind === "email" && opt) {
      setEmailContactName(opt.contact_name || "");
      setEmailAddr(opt.email || "");
    } else if (kind === "call" && opt) {
      setCallPhone(opt.phone || "");
      setCallContactName(opt.contact_name || "");
    }
    setModalKind(kind);
  }

  async function handleModalSubmit(e: React.FormEvent) {
    e.preventDefault();
    setSaving(true);
    try {
      if (modalKind === "email") {
        const res = await api.logEmail({
          signal_id: selLeadId,
          contact_name: emailContactName,
          contact_email: emailAddr,
          email_type: emailType,
          subject: emailSubject,
          message_or_template: emailBody,
          outcome: emailOutcome,
          reply_text: emailReplyText,
          sentiment: emailSentiment,
          next_step: emailNextStep,
        });
        onToast(res.opportunity_created ? "Manual email logged and opportunity created." : "Manual email logged.");
        setEmailSubject("");
        setEmailBody("");
        setEmailReplyText("");
        setEmailNextStep("");
      } else if (modalKind === "call") {
        const res = await api.logCall({
          signal_id: selLeadId,
          number_called: callPhone,
          outcome: callOutcome,
          contact_name: callContactName,
          contact_role: callContactRole,
          notes: callNotes,
          callback_date: callCbDate,
          owner_takeover_needed: callTakeover,
        });
        onToast(res.opportunity_created ? "Manual call logged and opportunity created." : "Manual call logged.");
        setCallNotes("");
      } else if (modalKind === "social") {
        const res = await api.logSocial({
          signal_id: selLeadId,
          platform: socPlatform,
          profile_url: socUrl,
          action: socAction,
          message_or_template: socMsg,
          outcome: socOutcome,
          reply_text: socReply,
          next_step: socNextStep,
        });
        onToast(res.opportunity_created ? "Social touch logged and opportunity created." : "Social touch logged.");
        setSocMsg("");
        setSocReply("");
        setSocNextStep("");
      } else if (modalKind === "new_task") {
        await api.createTask({
          signal_id: selLeadId,
          task_type: newTaskType,
          suggested_action: newTaskAction,
          why_now: newTaskWhy,
          assigned_to: newTaskAssignee,
          priority: newTaskPriority,
        });
        onToast("Work item assigned to outreach queue.");
      } else if (modalKind === "complete_task") {
        await api.completeTask(completeTaskId, taskOutcome);
        onToast("Task completed with outcome.");
        setTaskOutcome("");
      }
      setModalKind(null);
      await refresh(tab);
    } catch (err) {
      onToast(err instanceof Error ? err.message : "Could not save outreach action.");
    } finally {
      setSaving(false);
    }
  }

  if (loading && !data) {
    return (
      <section className="panel loading-skeleton-shell" aria-live="polite">
        <h1 className="page-title">Manual outreach workspace</h1>
        <p className="meta-line">Loading queued tasks and manual logs...</p>
      </section>
    );
  }

  if (error || !data) {
    return (
      <section className="panel" role="alert">
        <h1 className="page-title">Manual outreach workspace</h1>
        <p className="status-sentence">{error || "Could not load workspace."}</p>
        <button type="button" className="btn-primary" onClick={() => void refresh()}>Try again</button>
      </section>
    );
  }

  return (
    <>
      <div className="page-header-row wrap-mobile">
        <div className="page-title-stack">
          <h1 className="page-title">Manual outreach workspace</h1>
          <p className="meta-line">
            {data.business_name} | Automatic emails, calls, and social DMs stay locked off. Log manual work here.
          </p>
        </div>
        <div className="action-row-wrap">
          <button type="button" className="btn-primary" onClick={() => openLoggerForLead("call")}>
            Log manual call
          </button>
          <button type="button" className="btn-ghost" onClick={() => openLoggerForLead("email")}>
            Log manual email
          </button>
          <button type="button" className="btn-ghost" onClick={() => openLoggerForLead("social")}>
            Log social touch
          </button>
          <button type="button" className="btn-ghost" onClick={() => openLoggerForLead("new_task")}>
            Assign task
          </button>
          {data.tenant_id === "denialsdoctor" ? (
            <button type="button" className="btn-ghost" onClick={() => onNavigateUrl("/calls")}>
              Open live Call desk
            </button>
          ) : null}
        </div>
      </div>

      {/* Workspace tabs */}
      <div className="filter-tabs" role="tablist" aria-label="Workspace queues">
        {WORKSPACE_TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={tab === t.key}
            className="filter-tab tabular"
            onClick={() => setTab(t.key)}
          >
            {t.label} ({data.tab_counts[t.key] ?? 0})
          </button>
        ))}
      </div>

      <section className="panel" aria-label="Outreach queue">
        {data.tasks.length === 0 ? (
          <p className="meta-line" style={{ margin: 0 }}>
            No open items in {WORKSPACE_TABS.find((x) => x.key === tab)?.label.toLowerCase()}. Use "Assign task" or log an email, call, or social touch directly.
          </p>
        ) : (
          <ul className="row-list">
            {data.tasks.map((task) => (
              <li key={`${task.task_type}-${task.id}-${task.signal_id}`} className="row-list-item">
                <div className="lead-row-main">
                  <button
                    type="button"
                    className="inline-link-btn"
                    style={{ textAlign: "left", justifyContent: "flex-start" }}
                    onClick={() => onOpenLead(task.signal_id)}
                  >
                    {task.lead_name}
                  </button>
                  <p className="status-sentence">{task.suggested_action}</p>
                  {task.why_now ? <p className="meta-line">Why now: {task.why_now}</p> : null}
                  {task.script_draft ? <p className="meta-line">Draft: {task.script_draft}</p> : null}
                  <p className="meta-line tabular">
                    Assigned: {task.assigned_to || "Unassigned"} | Priority: {task.priority}
                    {task.lead_location ? ` | ${task.lead_location}` : ""}
                  </p>
                </div>
                <div className="lead-row-actions">
                  {task.id > 0 && task.status === "pending" ? (
                    <button
                      type="button"
                      className="btn-primary"
                      onClick={() => {
                        setCompleteTaskId(task.id);
                        setTaskOutcome("");
                        setModalKind("complete_task");
                      }}
                    >
                      Log result
                    </button>
                  ) : null}
                  <button
                    type="button"
                    className="btn-ghost"
                    onClick={() => openLoggerForLead(tab === "email" ? "email" : tab === "social" ? "social" : "call", task.signal_id)}
                  >
                    Log {tab === "email" ? "email" : tab === "social" ? "social" : "call"}
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>

      {/* Recent Manual Logs Summary */}
      <div className="detail-grid-two">
        <section className="panel" aria-label="Recent manual emails">
          <h2 className="panel-heading tabular">Recent manual emails ({data.recent_email_logs.length})</h2>
          {data.recent_email_logs.length === 0 ? (
            <p className="meta-line">No manual emails logged yet.</p>
          ) : (
            <ul className="row-list">
              {data.recent_email_logs.slice(0, 6).map((em, i) => (
                <li key={`em-${String(em.id || i)}`} className="row-list-item">
                  <div className="lead-row-main">
                    <p className="status-sentence">{String(em.lead_name)} | {String(em.subject || em.email_type)}</p>
                    <p className="meta-line">
                      To: {String(em.contact_email || "Missing email")} | Outcome: {String(em.outcome)}
                      {em.sentiment ? ` (${String(em.sentiment)})` : ""} | By {String(em.sent_by)}
                    </p>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>

        <section className="panel" aria-label="Recent manual calls and social">
          <h2 className="panel-heading tabular">Recent manual calls ({data.recent_call_logs.length}) & social ({data.recent_social_logs.length})</h2>
          {data.recent_call_logs.length === 0 && data.recent_social_logs.length === 0 ? (
            <p className="meta-line">No manual calls or social touches logged yet.</p>
          ) : (
            <ul className="row-list">
              {data.recent_call_logs.slice(0, 4).map((cl, i) => (
                <li key={`cl-${String(cl.id || i)}`} className="row-list-item">
                  <div className="lead-row-main">
                    <p className="status-sentence">Call: {String(cl.lead_name)} ({String(cl.outcome).replace(/_/g, " ")})</p>
                    <p className="meta-line">
                      {String(cl.notes || "No call note")} | By {String(cl.called_by)}
                    </p>
                  </div>
                </li>
              ))}
              {data.recent_social_logs.slice(0, 4).map((sc, i) => (
                <li key={`sc-${String(sc.id || i)}`} className="row-list-item">
                  <div className="lead-row-main">
                    <p className="status-sentence">{String(sc.platform)}: {String(sc.lead_name)} ({String(sc.action).replace(/_/g, " ")})</p>
                    <p className="meta-line">
                      Outcome: {String(sc.outcome).replace(/_/g, " ")} | By {String(sc.done_by)}
                    </p>
                  </div>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>

      {/* Native Dialog Modal for Loggers & Task Completion */}
      <dialog ref={dialogRef} className="console-dialog" onClose={() => setModalKind(null)}>
        {modalKind ? (
          <form onSubmit={(e) => void handleModalSubmit(e)}>
            <h2 className="panel-heading">
              {modalKind === "email" && "Log manual email"}
              {modalKind === "call" && "Log manual call"}
              {modalKind === "social" && "Log manual social activity"}
              {modalKind === "new_task" && "Assign manual outreach task"}
              {modalKind === "complete_task" && "Complete task with outcome"}
            </h2>

            {modalKind !== "complete_task" ? (
              <div className="field-group">
                <label htmlFor="ws-lead" className="field-label">Lead / organisation</label>
                <select
                  id="ws-lead"
                  className="field-input"
                  required
                  value={selLeadId}
                  onChange={(e) => setSelLeadId(e.target.value)}
                >
                  {data.lead_options.map((opt) => (
                    <option key={opt.signal_id} value={opt.signal_id}>
                      {opt.organisation} ({opt.enrichment_status === "needs_research" ? "Needs research" : "Ready"})
                    </option>
                  ))}
                </select>
              </div>
            ) : null}

            {modalKind === "complete_task" ? (
              <div className="field-group">
                <label htmlFor="ws-task-outcome" className="field-label">Task outcome (required before closing)</label>
                <input
                  id="ws-task-outcome"
                  type="text"
                  className="field-input"
                  placeholder="For example: Sent follow-up email / Left voicemail / Spoke with decision-maker"
                  value={taskOutcome}
                  onChange={(e) => setTaskOutcome(e.target.value)}
                />
              </div>
            ) : null}

            {modalKind === "email" ? (
              <>
                <div className="settings-grid">
                  <div className="field-group">
                    <label htmlFor="em-cname" className="field-label">Contact name</label>
                    <input id="em-cname" type="text" className="field-input" value={emailContactName} onChange={(e) => setEmailContactName(e.target.value)} />
                  </div>
                  <div className="field-group">
                    <label htmlFor="em-caddr" className="field-label">Contact email</label>
                    <input id="em-caddr" type="email" className="field-input" value={emailAddr} onChange={(e) => setEmailAddr(e.target.value)} />
                  </div>
                </div>
                <div className="settings-grid">
                  <div className="field-group">
                    <label htmlFor="em-type" className="field-label">Email type</label>
                    <select id="em-type" className="field-input" value={emailType} onChange={(e) => setEmailType(e.target.value)}>
                      <option value="first_email">First email</option>
                      <option value="follow_up">Follow-up</option>
                      <option value="reply">Reply</option>
                    </select>
                  </div>
                  <div className="field-group">
                    <label htmlFor="em-outcome" className="field-label">Outcome</label>
                    <select id="em-outcome" className="field-input" value={emailOutcome} onChange={(e) => setEmailOutcome(e.target.value)}>
                      <option value="sent">Sent</option>
                      <option value="no_reply_yet">No reply yet</option>
                      <option value="replied">Replied</option>
                      <option value="bounced">Bounced</option>
                    </select>
                  </div>
                </div>
                <div className="field-group">
                  <label htmlFor="em-subj" className="field-label">Subject</label>
                  <input id="em-subj" type="text" required className="field-input" value={emailSubject} onChange={(e) => setEmailSubject(e.target.value)} />
                </div>
                <div className="field-group">
                  <label htmlFor="em-body" className="field-label">Message sent or template used</label>
                  <textarea id="em-body" rows={2} className="field-textarea" value={emailBody} onChange={(e) => setEmailBody(e.target.value)} />
                </div>
                <div className="settings-grid">
                  <div className="field-group">
                    <label htmlFor="em-sent" className="field-label">Reply sentiment (if replied)</label>
                    <select id="em-sent" className="field-input" value={emailSentiment} onChange={(e) => setEmailSentiment(e.target.value)}>
                      <option value="">None yet</option>
                      <option value="positive">Positive (creates opportunity)</option>
                      <option value="question">Question</option>
                      <option value="not_interested">Not interested</option>
                      <option value="out_of_office">Out of office</option>
                      <option value="bounce">Bounce</option>
                      <option value="unclear">Unclear</option>
                    </select>
                  </div>
                  <div className="field-group">
                    <label htmlFor="em-next" className="field-label">Next step (required for positive reply)</label>
                    <input id="em-next" type="text" className="field-input" value={emailNextStep} onChange={(e) => setEmailNextStep(e.target.value)} />
                  </div>
                </div>
                <div className="field-group">
                  <label htmlFor="em-reply" className="field-label">Reply text (if received)</label>
                  <textarea id="em-reply" rows={2} className="field-textarea" value={emailReplyText} onChange={(e) => setEmailReplyText(e.target.value)} />
                </div>
              </>
            ) : null}

            {modalKind === "call" ? (
              <>
                <div className="settings-grid">
                  <div className="field-group">
                    <label htmlFor="cl-phone" className="field-label">Number called</label>
                    <input id="cl-phone" type="text" className="field-input tabular" value={callPhone} onChange={(e) => setCallPhone(e.target.value)} />
                  </div>
                  <div className="field-group">
                    <label htmlFor="cl-outcome" className="field-label">Call outcome</label>
                    <select id="cl-outcome" className="field-input" value={callOutcome} onChange={(e) => setCallOutcome(e.target.value)}>
                      <option value="no_answer">No answer</option>
                      <option value="voicemail">Voicemail</option>
                      <option value="gatekeeper">Gatekeeper</option>
                      <option value="wrong_number">Wrong number</option>
                      <option value="connected">Connected</option>
                      <option value="decision_maker_reached">Decision-maker reached</option>
                      <option value="interested">Interested (creates opportunity)</option>
                      <option value="not_interested">Not interested</option>
                      <option value="callback">Callback</option>
                      <option value="meeting_booked">Meeting booked (creates opportunity)</option>
                    </select>
                  </div>
                </div>
                <div className="settings-grid">
                  <div className="field-group">
                    <label htmlFor="cl-cname" className="field-label">Contact name (if known)</label>
                    <input id="cl-cname" type="text" className="field-input" value={callContactName} onChange={(e) => setCallContactName(e.target.value)} />
                  </div>
                  <div className="field-group">
                    <label htmlFor="cl-crole" className="field-label">Contact role</label>
                    <input id="cl-crole" type="text" className="field-input" value={callContactRole} onChange={(e) => setCallContactRole(e.target.value)} />
                  </div>
                </div>
                <div className="field-group">
                  <label htmlFor="cl-notes" className="field-label">Call notes</label>
                  <textarea id="cl-notes" rows={2} className="field-textarea" value={callNotes} onChange={(e) => setCallNotes(e.target.value)} />
                </div>
                <div className="settings-grid">
                  <div className="field-group">
                    <label htmlFor="cl-cb" className="field-label">Callback date (if needed)</label>
                    <input id="cl-cb" type="date" className="field-input" value={callCbDate} onChange={(e) => setCallCbDate(e.target.value)} />
                  </div>
                  <label className="check-row">
                    <input type="checkbox" className="check-box" checked={callTakeover} onChange={(e) => setCallTakeover(e.target.checked)} />
                    Owner takeover needed
                  </label>
                </div>
              </>
            ) : null}

            {modalKind === "social" ? (
              <>
                <div className="settings-grid">
                  <div className="field-group">
                    <label htmlFor="sc-plat" className="field-label">Platform</label>
                    <select id="sc-plat" className="field-input" value={socPlatform} onChange={(e) => setSocPlatform(e.target.value)}>
                      <option value="LinkedIn">LinkedIn</option>
                      <option value="Facebook">Facebook</option>
                      <option value="Instagram">Instagram</option>
                      <option value="X">X</option>
                      <option value="Other">Other</option>
                    </select>
                  </div>
                  <div className="field-group">
                    <label htmlFor="sc-act" className="field-label">Manual action</label>
                    <select id="sc-act" className="field-input" value={socAction} onChange={(e) => setSocAction(e.target.value)}>
                      <option value="viewed_profile">Viewed profile</option>
                      <option value="sent_connection_request">Sent connection request</option>
                      <option value="sent_dm">Sent DM</option>
                      <option value="commented">Commented</option>
                      <option value="replied">Replied</option>
                      <option value="posted">Posted</option>
                      <option value="liked">Liked</option>
                      <option value="other">Other</option>
                    </select>
                  </div>
                </div>
                <div className="field-group">
                  <label htmlFor="sc-url" className="field-label">Profile URL</label>
                  <input id="sc-url" type="url" className="field-input" placeholder="https://www.linkedin.com/in/..." value={socUrl} onChange={(e) => setSocUrl(e.target.value)} />
                </div>
                <div className="field-group">
                  <label htmlFor="sc-msg" className="field-label">Message used or template ID</label>
                  <textarea id="sc-msg" rows={2} className="field-textarea" value={socMsg} onChange={(e) => setSocMsg(e.target.value)} />
                </div>
                <div className="settings-grid">
                  <div className="field-group">
                    <label htmlFor="sc-out" className="field-label">Outcome</label>
                    <select id="sc-out" className="field-input" value={socOutcome} onChange={(e) => setSocOutcome(e.target.value)}>
                      <option value="no_response">No response</option>
                      <option value="replied">Replied</option>
                      <option value="positive">Positive (creates opportunity)</option>
                      <option value="not_interested">Not interested</option>
                      <option value="blocked">Blocked</option>
                      <option value="needs_follow_up">Needs follow-up</option>
                    </select>
                  </div>
                  <div className="field-group">
                    <label htmlFor="sc-next" className="field-label">Next step</label>
                    <input id="sc-next" type="text" className="field-input" value={socNextStep} onChange={(e) => setSocNextStep(e.target.value)} />
                  </div>
                </div>
                <div className="field-group">
                  <label htmlFor="sc-rep" className="field-label">Reply text (if any)</label>
                  <textarea id="sc-rep" rows={2} className="field-textarea" value={socReply} onChange={(e) => setSocReply(e.target.value)} />
                </div>
              </>
            ) : null}

            {modalKind === "new_task" ? (
              <>
                <div className="settings-grid">
                  <div className="field-group">
                    <label htmlFor="nt-type" className="field-label">Task queue</label>
                    <select id="nt-type" className="field-input" value={newTaskType} onChange={(e) => setNewTaskType(e.target.value)}>
                      <option value="call">Call task</option>
                      <option value="email">Email task</option>
                      <option value="social">Social task</option>
                      <option value="research">Research task</option>
                      <option value="follow_up">Follow-up task</option>
                      <option value="owner_review">Owner review</option>
                    </select>
                  </div>
                  <div className="field-group">
                    <label htmlFor="nt-prio" className="field-label">Priority</label>
                    <select id="nt-prio" className="field-input" value={newTaskPriority} onChange={(e) => setNewTaskPriority(e.target.value)}>
                      <option value="high">High</option>
                      <option value="medium">Medium</option>
                      <option value="low">Low</option>
                    </select>
                  </div>
                </div>
                <div className="field-group">
                  <label htmlFor="nt-act" className="field-label">Suggested action</label>
                  <input id="nt-act" type="text" required className="field-input" value={newTaskAction} onChange={(e) => setNewTaskAction(e.target.value)} />
                </div>
                <div className="field-group">
                  <label htmlFor="nt-why" className="field-label">Why now</label>
                  <input id="nt-why" type="text" className="field-input" value={newTaskWhy} onChange={(e) => setNewTaskWhy(e.target.value)} />
                </div>
                <div className="field-group">
                  <label htmlFor="nt-emp" className="field-label">Assigned employee</label>
                  <input id="nt-emp" type="text" className="field-input" value={newTaskAssignee} onChange={(e) => setNewTaskAssignee(e.target.value)} />
                </div>
              </>
            ) : null}

            <div className="dialog-actions">
              <button type="button" className="btn-ghost" onClick={() => setModalKind(null)}>Cancel</button>
              <button type="submit" className="btn-primary" disabled={saving}>
                {saving ? "Saving..." : "Save to CRM"}
              </button>
            </div>
          </form>
        ) : null}
      </dialog>
    </>
  );
}
