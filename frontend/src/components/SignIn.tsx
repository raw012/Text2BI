import { useEffect, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import { api, SIGNED_OUT } from "../lib/api";

/** Shows the app only to a signed-in account. The API checks this again on every request. */
export function SignIn({ children }: { children: ReactNode }) {
  const [state, setState] = useState<"checking" | "out" | "in">("checking");
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [keepDays, setKeepDays] = useState<number | null>(null);

  useEffect(() => {
    api.config().then((config) => setKeepDays(config.keep_days)).catch(() => undefined);
    api.me().then(() => setState("in")).catch(() => setState("out"));
    const signedOut = () => setState("out");
    window.addEventListener(SIGNED_OUT, signedOut);
    return () => window.removeEventListener(SIGNED_OUT, signedOut);
  }, []);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await api.signIn(mode, email, password);
      setPassword("");
      setState("in");
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Could not sign in.");
    } finally {
      setBusy(false);
    }
  }

  if (state === "checking") return null;
  if (state === "in") return <>{children}</>;
  const joining = mode === "register";
  return (
    <main className="sign-in">
      <form onSubmit={submit}>
        <strong>Text2BI</strong>
        <h1>{joining ? "Create your account" : "Sign in"}</h1>
        <p>Your data and dashboards are visible only to your account.</p>
        {keepDays && <p>This is an online demo. Uploaded data is deleted after {keepDays} days, so don't upload anything private.</p>}
        <label>Email<input type="email" required autoComplete="email" value={email} onChange={(event) => setEmail(event.target.value)} /></label>
        <label>Password<input type="password" required minLength={joining ? 10 : undefined} maxLength={256} autoComplete={joining ? "new-password" : "current-password"} value={password} onChange={(event) => setPassword(event.target.value)} /></label>
        {joining && <small>Use at least 10 characters.</small>}
        {error && <p role="alert" className="sign-in-error">{error}</p>}
        <button className="dark-button" disabled={busy}>{busy ? "One moment…" : joining ? "Create account" : "Sign in"}</button>
        <button type="button" className="sign-in-switch" onClick={() => { setMode(joining ? "login" : "register"); setError(""); }}>
          {joining ? "I already have an account" : "Create an account"}
        </button>
      </form>
    </main>
  );
}
