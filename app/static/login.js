import { createClient } from "https://esm.sh/@supabase/supabase-js@2";

const cfg = document.getElementById("cfg").dataset;
const supabase = createClient(cfg.url, cfg.key, { auth: { flowType: "implicit", persistSession: false } });
const status = document.getElementById("status");

async function exchange(session) {
  status.textContent = "Signing you in…";
  const r = await fetch("/auth/session", {
    method: "POST", headers: { "Content-Type": "application/json" }, credentials: "same-origin",
    body: JSON.stringify({ access_token: session.access_token }),
  });
  const data = await r.json().catch(() => ({}));
  await supabase.auth.signOut({ scope: "local" });
  if (r.ok && data.ok) { window.location.replace(data.redirect || "/"); }
  else { status.textContent = data.error || data.detail || "Sign-in failed."; }
}

supabase.auth.onAuthStateChange((_event, session) => { if (session) exchange(session); });

document.getElementById("magic").addEventListener("submit", async (e) => {
  e.preventDefault();
  const email = new FormData(e.target).get("email");
  status.textContent = "Sending…";
  const { error } = await supabase.auth.signInWithOtp({ email, options: { emailRedirectTo: window.location.origin + "/login", shouldCreateUser: true } });
  status.textContent = error ? error.message : "Check your email for the sign-in link.";
});
