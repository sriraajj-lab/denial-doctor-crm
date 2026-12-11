import { useEffect, useRef, useState } from "react";
import { api, setCsrfToken, type AuthMeResponse, type GlossaryResponse } from "./api";
import { AuthScreen } from "./AuthScreen";
import { CallDeskScreen } from "./CallDeskScreen";
import { HealthScreen } from "./HealthScreen";
import { LeadDetailScreen } from "./LeadDetailScreen";
import { LeadsScreen } from "./LeadsScreen";
import { OpportunitiesScreen } from "./OpportunitiesScreen";
import { ProfileDocsResearchScreen } from "./ProfileDocsResearchScreen";
import { ReportsQualityScreen } from "./ReportsQualityScreen";
import { SettingsScreen } from "./SettingsScreen";
import { TodayScreen } from "./TodayScreen";
import { WorkspaceScreen } from "./WorkspaceScreen";

type ScreenKey =
  | "today"
  | "workspace"
  | "calls"
  | "leads"
  | "lead_detail"
  | "opportunities"
  | "reports"
  | "profile"
  | "health"
  | "settings";

interface ParsedLocation {
  screen: ScreenKey;
  signalId: string;
  queryString: string;
}

function parseLocation(pathname: string, search: string): ParsedLocation {
  const clean = pathname.replace(/\/+$/, "") || "/";
  if (clean.startsWith("/leads/")) {
    const id = decodeURIComponent(clean.slice("/leads/".length)).trim();
    if (id) {
      return { screen: "lead_detail", signalId: id, queryString: search };
    }
  }
  if (clean === "/leads") return { screen: "leads", signalId: "", queryString: search };
  if (clean.startsWith("/workspace")) return { screen: "workspace", signalId: "", queryString: search };
  if (clean.startsWith("/calls")) return { screen: "calls", signalId: "", queryString: search };
  if (clean.startsWith("/opportunities")) return { screen: "opportunities", signalId: "", queryString: search };
  if (clean.startsWith("/reports")) return { screen: "reports", signalId: "", queryString: search };
  if (clean.startsWith("/profile")) return { screen: "profile", signalId: "", queryString: search };
  if (clean.startsWith("/health")) return { screen: "health", signalId: "", queryString: search };
  if (clean.startsWith("/settings")) return { screen: "settings", signalId: "", queryString: search };
  return { screen: "today", signalId: "", queryString: search };
}

const NAV_TABS: Array<{ key: ScreenKey; label: string; path: string }> = [
  { key: "today", label: "Today", path: "/" },
  { key: "workspace", label: "Workspace", path: "/workspace" },
  { key: "leads", label: "Leads", path: "/leads" },
  { key: "opportunities", label: "Opportunities", path: "/opportunities" },
  { key: "reports", label: "Reports", path: "/reports" },
  { key: "profile", label: "Profile", path: "/profile" },
  { key: "settings", label: "Settings", path: "/settings" },
];

export function App() {
  const [authState, setAuthState] = useState<AuthMeResponse | null>(null);
  const [authLoading, setAuthLoading] = useState(true);
  const [authError, setAuthError] = useState("");
  const [loc, setLoc] = useState<ParsedLocation>(() =>
    parseLocation(window.location.pathname, window.location.search)
  );
  const [glossary, setGlossary] = useState<GlossaryResponse | null>(null);
  const [glossaryOpen, setGlossaryOpen] = useState(false);
  const [toast, setToast] = useState("");
  const glossaryRef = useRef<HTMLDialogElement>(null);

  async function loadSession() {
    setAuthLoading(true);
    setAuthError("");
    try {
      const me = await api.getMe();
      setAuthState(me);
      if (me.authenticated && me.csrf_token) {
        setCsrfToken(me.csrf_token);
        document.title = `${me.profile.business_name} CRM`;
        void api.getGlossary().then(setGlossary).catch(() => undefined);
      } else {
        setCsrfToken("");
        document.title = `${me.profile.business_name} CRM - Sign in`;
      }
    } catch (err) {
      setAuthError(err instanceof Error ? err.message : "Host validation or server check failed.");
    } finally {
      setAuthLoading(false);
    }
  }

  useEffect(() => {
    void loadSession();
    const onPop = () => setLoc(parseLocation(window.location.pathname, window.location.search));
    window.addEventListener("popstate", onPop);
    return () => window.removeEventListener("popstate", onPop);
  }, []);

  useEffect(() => {
    if (CSS.supports("container-type", "scroll-state")) return;
    const bar = document.querySelector(".top-bar") as HTMLElement | null;
    if (!bar) return;
    let lastY = window.scrollY;
    const onScroll = () => {
      const y = Math.max(0, Math.min(window.scrollY, document.documentElement.scrollHeight - window.innerHeight));
      if (y === lastY) return;
      bar.classList.toggle("is-hidden", y > lastY && y > bar.offsetHeight);
      lastY = y;
    };
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  useEffect(() => {
    const dlg = glossaryRef.current;
    if (!dlg) return;
    if (glossaryOpen && !dlg.open) dlg.showModal();
    if (!glossaryOpen && dlg.open) dlg.close();
  }, [glossaryOpen]);

  useEffect(() => {
    if (!toast) return;
    const t = window.setTimeout(() => setToast(""), 3500);
    return () => window.clearTimeout(t);
  }, [toast]);

  function navigateToUrl(rawUrl: string, replace = false) {
    const parsed = new URL(rawUrl, window.location.origin);
    const nextPath = parsed.pathname + parsed.search;
    const update = () => {
      if (replace) {
        window.history.replaceState({}, "", nextPath);
      } else {
        window.history.pushState({}, "", nextPath);
      }
      setLoc(parseLocation(parsed.pathname, parsed.search));
      window.scrollTo({ top: 0 });
    };
    const doc = document as Document & { startViewTransition?: (cb: () => void) => void };
    if (doc.startViewTransition && parsed.pathname !== window.location.pathname) {
      doc.startViewTransition(update);
    } else {
      update();
    }
  }

  async function handleLogout() {
    try {
      await api.logout();
    } finally {
      setCsrfToken("");
      await loadSession();
    }
  }

  if (authLoading && !authState) {
    return (
      <main className="main-container auth-shell">
        <section className="panel auth-card" aria-live="polite">
          <h1 className="page-title">Loading CRM session</h1>
          <p className="meta-line">Checking host profile and login security...</p>
        </section>
      </main>
    );
  }

  if (authError || !authState) {
    return (
      <main className="main-container auth-shell">
        <section className="panel auth-card" role="alert">
          <h1 className="page-title">Access check failed</h1>
          <p className="status-sentence">{authError || "Could not verify CRM host."}</p>
        </section>
      </main>
    );
  }

  if (!authState.authenticated) {
    return <AuthScreen authState={authState} onAuthenticated={loadSession} />;
  }

  const activeNavKey: ScreenKey =
    loc.screen === "lead_detail" ? "leads" : loc.screen === "calls" ? "workspace" : loc.screen === "health" ? "settings" : loc.screen;
  const prof = authState.profile;
  const helpInfo = glossary?.screens?.[loc.screen] || {
    title: `${prof.business_name} CRM`,
    summary: "Manual-first sales CRM: research verified leads, log manual outreach, inspect quality flags, and review daily reports.",
  };

  return (
    <>
      <header className="top-bar">
        <div className="top-bar-inner">
          <div className="brand-group">
            <a
              href="/"
              className="brand-title"
              onClick={(e) => {
                e.preventDefault();
                navigateToUrl("/");
              }}
            >
              {prof.business_name}
            </a>
            <nav className="nav-segment" aria-label="Main screens">
              {NAV_TABS.map((t) => (
                <button
                  key={t.key}
                  type="button"
                  className="nav-tab"
                  aria-current={activeNavKey === t.key ? "page" : undefined}
                  onClick={() => navigateToUrl(t.path)}
                >
                  {t.label}
                </button>
              ))}
            </nav>
          </div>

          <div className="header-utils">
            <button type="button" className="btn-ghost" popoverTarget="screen-help-popover">
              Help
            </button>
            <button type="button" className="btn-ghost" onClick={() => setGlossaryOpen(true)}>
              Glossary
            </button>
            <button type="button" className="btn-ghost" onClick={() => void handleLogout()}>
              Sign out
            </button>
          </div>
        </div>
      </header>

      <div id="screen-help-popover" popover="auto" className="help-popover">
        <h2 className="panel-heading">{helpInfo.title}</h2>
        <p>{helpInfo.summary}</p>
      </div>

      <main className="main-container">
        {prof.needs_business_info_message && loc.screen !== "profile" ? (
          <section className="panel status-banner" role="status" style={{ marginBottom: "16px" }}>
            <div className="status-line-content">
              <span className="status-dot amber" aria-hidden="true" />
              <p className="status-sentence">{prof.needs_business_info_message}</p>
            </div>
            <button type="button" className="btn-primary" onClick={() => navigateToUrl("/profile")}>
              Complete business profile
            </button>
          </section>
        ) : null}

        {loc.screen === "today" ? (
          <TodayScreen
            onStartCalling={() => navigateToUrl("/calls")}
            onNavigateUrl={(url) => navigateToUrl(url)}
            onToast={setToast}
          />
        ) : loc.screen === "workspace" ? (
          <WorkspaceScreen
            onNavigateUrl={(url) => navigateToUrl(url)}
            onOpenLead={(id) => navigateToUrl(`/leads/${encodeURIComponent(id)}`)}
            onToast={setToast}
          />
        ) : loc.screen === "leads" ? (
          <LeadsScreen
            initialQueryString={loc.queryString}
            onOpenLead={(id) => navigateToUrl(`/leads/${encodeURIComponent(id)}`)}
            onNavigateUrl={(url) => navigateToUrl(url, true)}
            onToast={setToast}
          />
        ) : loc.screen === "lead_detail" ? (
          <LeadDetailScreen
            signalId={loc.signalId}
            onBack={() => {
              if (window.history.length > 1) {
                window.history.back();
              } else {
                navigateToUrl("/leads");
              }
            }}
            onToast={setToast}
          />
        ) : loc.screen === "calls" ? (
          <CallDeskScreen
            onOpenLead={(id) => navigateToUrl(`/leads/${encodeURIComponent(id)}`)}
            onToast={setToast}
          />
        ) : loc.screen === "opportunities" ? (
          <OpportunitiesScreen
            onOpenLead={(id) => navigateToUrl(`/leads/${encodeURIComponent(id)}`)}
            onStartCalling={() => navigateToUrl("/workspace")}
            onToast={setToast}
          />
        ) : loc.screen === "reports" ? (
          <ReportsQualityScreen currentUser={authState.user} onToast={setToast} />
        ) : loc.screen === "profile" ? (
          <ProfileDocsResearchScreen onToast={setToast} />
        ) : loc.screen === "health" ? (
          <HealthScreen onToast={setToast} />
        ) : (
          <SettingsScreen
            currentUser={authState.user}
            onNavigateUrl={(url) => navigateToUrl(url)}
            onToast={setToast}
          />
        )}
      </main>

      <dialog
        ref={glossaryRef}
        className="console-dialog"
        aria-label="Plain-English Glossary"
        onClose={() => setGlossaryOpen(false)}
      >
        <div className="page-header-row">
          <h2 className="panel-heading">Glossary (Plain English)</h2>
          <button type="button" className="btn-ghost" onClick={() => setGlossaryOpen(false)}>
            Close
          </button>
        </div>
        <ul className="row-list">
          {(glossary?.glossary || []).map((item) => (
            <li key={item.term} className="row-list-item">
              <div>
                <p className="status-sentence">{item.term}</p>
                <p className="meta-line">{item.definition}</p>
              </div>
            </li>
          ))}
        </ul>
      </dialog>

      {toast ? (
        <div className="toast-live" role="status" aria-live="polite">
          {toast}
        </div>
      ) : null}
    </>
  );
}
