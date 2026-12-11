import { useState } from "react";
import { api, setCsrfToken, type AuthMeResponse } from "./api";

interface AuthScreenProps {
  authState: AuthMeResponse;
  onAuthenticated: () => Promise<void>;
}

export function AuthScreen({ authState, onAuthenticated }: AuthScreenProps) {
  const isBootstrap = authState.needs_bootstrap;
  const prof = authState.profile;
  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(authState.access_denied_reason || "");

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const res = isBootstrap
        ? await api.bootstrap({ email, full_name: fullName, password })
        : await api.login({ email, password });
      setCsrfToken(res.csrf_token || "");
      await onAuthenticated();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Authentication failed.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="main-container auth-shell">
      <section className="panel auth-card" aria-label={isBootstrap ? "Create owner account" : "Sign in"}>
        <h1 className="page-title">{prof.business_name} CRM</h1>
        <p className="meta-line tabular">
          Host profile: {prof.subdomain || authState.host} | Status:{" "}
          {prof.status === "active" ? "Active manual CRM" : "Needs business information"}
        </p>

        {prof.needs_business_info_message ? (
          <div className="status-banner" role="status" style={{ marginTop: "12px" }}>
            <div className="status-line-content">
              <span className="status-dot amber" aria-hidden="true" />
              <p className="status-sentence">{prof.needs_business_info_message}</p>
            </div>
          </div>
        ) : null}

        <h2 className="panel-heading" style={{ marginTop: "16px" }}>
          {isBootstrap ? "Create first owner account" : "Sign in required"}
        </h2>
        <p className="meta-line" style={{ marginBottom: "16px" }}>
          {isBootstrap
            ? "Create the owner administrator login to secure access for this CRM profile."
            : "This workspace is private and manual-first. Sign in to view leads, log outreach, or edit profile settings."}
        </p>

        <form onSubmit={(e) => void handleSubmit(e)}>
          {isBootstrap ? (
            <div className="field-group">
              <label htmlFor="auth-name" className="field-label">Full name</label>
              <input
                id="auth-name"
                type="text"
                required
                className="field-input"
                autoComplete="name"
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
              />
            </div>
          ) : null}

          <div className="field-group">
            <label htmlFor="auth-email" className="field-label">Work email</label>
            <input
              id="auth-email"
              type="email"
              required
              className="field-input"
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </div>

          <div className="field-group">
            <label htmlFor="auth-pw" className="field-label">
              Password {isBootstrap ? "(at least 12 characters with mixed letters and numbers/symbols)" : ""}
            </label>
            <input
              id="auth-pw"
              type="password"
              required
              minLength={isBootstrap ? 12 : 1}
              className="field-input"
              autoComplete={isBootstrap ? "new-password" : "current-password"}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>

          {error ? (
            <p className="status-sentence" role="alert" style={{ color: "var(--color-status-danger-fg)", marginBottom: "12px" }}>
              {error}
            </p>
          ) : null}

          <button type="submit" className="btn-primary" disabled={busy} style={{ width: "100%" }}>
            {busy ? "Verifying..." : isBootstrap ? "Create owner account and enter CRM" : "Sign in to CRM"}
          </button>
        </form>
      </section>
    </main>
  );
}
