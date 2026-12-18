// Sharing the laptop with friends: joining with an invite, the privacy notice,
// the guest's limits in the chat, and the host dashboard.
import { useEffect, useState } from "react";
import { api } from "./api";

function Notice({ error, kind = "error" }) {
  if (!error) return null;
  return <div className={`notice ${kind}`}>{String(error.message || error)}</div>;
}

function Brand() {
  return (
    <div className="brand">
      <span className="brand-mark">S</span>
      <div><strong>Sovereign AI</strong><small>Private local intelligence</small></div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// JoinPage: someone opened /#join=CODE (or typed a code) and creates a guest account.
// ---------------------------------------------------------------------------

export function JoinPage({ initialCode = "", onJoined, onBack }) {
  const [code, setCode] = useState(initialCode);
  const [invite, setInvite] = useState(null);
  const [form, setForm] = useState({ name: "", username: "", password: "", confirmation: "" });
  const [accepted, setAccepted] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const androidApp = useAndroidApp();

  async function check(event, value = code) {
    event?.preventDefault();
    setError("");
    setBusy(true);
    try {
      setInvite(await api.invitePreview(value.trim()));
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect
    if (initialCode) check(null, initialCode);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function join(event) {
    event.preventDefault();
    setError("");
    if (form.password !== form.confirmation) { setError("Passwords do not match."); return; }
    setBusy(true);
    try {
      const result = await api.join({
        code: code.trim(), username: form.username, name: form.name, password: form.password,
        accept_privacy: accepted,
      });
      onJoined(result.user);
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="login-shell">
      <section className="login-card">
        <Brand />
        <p className="eyebrow">JOIN WITH AN INVITE</p>
        {!invite ? (
          <>
            <h1>Use a friend's AI server.</h1>
            <p className="muted">Ask the host for an invite code, or open the invite link they sent you.</p>
            <Notice error={error} />
            <form className="login-form" onSubmit={check}>
              <label>Invite code
                <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="ABCD-EFGH-JKLM"
                  autoCapitalize="characters" autoComplete="off" required />
              </label>
              <button className="primary" disabled={busy}>{busy ? "Checking…" : "Continue"}</button>
            </form>
          </>
        ) : (
          <>
            <h1>Join {invite.host_name}'s server.</h1>
            {isAndroid() && androidApp && (
              <div className="app-banner">
                <a className="secondary" href={api.androidAppUrl}>Get the Android app</a>
                <a className="text-button" href={openInAppLink(`${window.location.origin}/#join=${code.trim()}`)}>Open in the app</a>
              </div>
            )}
            <ul className="invite-facts">
              <li>{invite.daily_limit} messages a day</li>
              <li>{invite.allow_files ? "Photos and files allowed" : "Text only (no uploads)"}</li>
              <li>{invite.allow_code ? "Can run code in the sandbox" : "No code execution"}</li>
            </ul>
            <div className={`privacy-box ${invite.privacy_mode}`}>
              <strong>{invite.privacy_mode === "team" ? "Team mode: the host can read your chats" : "Private mode"}</strong>
              <p>{invite.privacy_text}</p>
            </div>
            <Notice error={error} />
            <form className="login-form" onSubmit={join}>
              <label>Your name<input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} autoComplete="name" required /></label>
              <label>Username<input value={form.username} onChange={(e) => setForm({ ...form, username: e.target.value })} autoComplete="username" autoCapitalize="none" required /></label>
              <label>Password<input type="password" minLength="8" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} autoComplete="new-password" required /></label>
              <label>Confirm password<input type="password" value={form.confirmation} onChange={(e) => setForm({ ...form, confirmation: e.target.value })} autoComplete="new-password" required /></label>
              <label className="check-row">
                <input type="checkbox" checked={accepted} onChange={(e) => setAccepted(e.target.checked)} />
                I have read the notice above and agree.
              </label>
              <button className="primary" disabled={busy || !accepted}>{busy ? "Joining…" : "Join"}</button>
            </form>
          </>
        )}
        {onBack && <button className="text-button" style={{ marginTop: "1rem" }} onClick={onBack}>← Back</button>}
      </section>
    </main>
  );
}

// ---------------------------------------------------------------------------
// ConsentGate: the host switched privacy mode; the guest must read and accept.
// ---------------------------------------------------------------------------

export function ConsentGate({ access, onAccepted, onLeave }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function accept() {
    setBusy(true);
    try {
      onAccepted(await api.consent());
    } catch (requestError) {
      setError(requestError.message);
    } finally {
      setBusy(false);
    }
  }
  async function leave() {
    if (!window.confirm("Delete your account and everything you stored on this server?")) return;
    try {
      await api.deleteMe();
      onLeave();
    } catch (requestError) {
      setError(requestError.message);
    }
  }
  return (
    <main className="login-shell">
      <section className="login-card">
        <Brand />
        <p className="eyebrow">PRIVACY NOTICE CHANGED</p>
        <h1>{access.privacy_mode === "team" ? "The host switched to team mode." : "The host switched to private mode."}</h1>
        <div className={`privacy-box ${access.privacy_mode}`}><p>{access.privacy_text}</p></div>
        <p className="muted">Your earlier chats stay as they were shared before. Accept to keep using this server, or leave and delete your data.</p>
        <Notice error={error} />
        <button className="primary" onClick={accept} disabled={busy}>Accept and continue</button>
        <button className="text-button" style={{ marginTop: "1rem" }} onClick={leave}>Leave and delete my data</button>
      </section>
    </main>
  );
}

// ---------------------------------------------------------------------------
// AccessBar: a guest's remaining messages, or why they cannot send right now.
// ---------------------------------------------------------------------------

export function AccessBar({ access }) {
  if (!access || access.role !== "guest") return null;
  const left = Math.max(0, access.daily_limit - access.used_today);
  return (
    <div className={`access-bar ${access.can_send ? "" : "blocked"}`}>
      {access.can_send
        ? <span>{left} of {access.daily_limit} messages left today · {access.privacy_mode === "team" ? "Team mode: the host can read chats" : "Private mode"}</span>
        : <span>{access.blocked_reason}</span>}
    </div>
  );
}

// ---------------------------------------------------------------------------
// HostPage: the owner's dashboard.
// ---------------------------------------------------------------------------

// Android: the APK is served by the host, and an installed app can open an
// invite link directly (sovereign://open?url=...).
const ANDROID_PACKAGE = "io.github.dhruvpurohitvit.sovereign";
const isAndroid = () => /android/i.test(navigator.userAgent) && !/SovereignApp/.test(navigator.userAgent);

function useAndroidApp() {
  const [available, setAvailable] = useState(false);
  useEffect(() => {
    api.appInfo().then((info) => setAvailable(Boolean(info.android_app))).catch(() => {});
  }, []);
  return available;
}

function openInAppLink(url) {
  return `intent://open?url=${encodeURIComponent(url)}#Intent;scheme=sovereign;package=${ANDROID_PACKAGE};end`;
}

const EXPIRY_CHOICES = [[1, "1 hour"], [24, "1 day"], [72, "3 days"], [168, "1 week"], [720, "30 days"]];

function ago(iso) {
  if (!iso) return "never";
  const seconds = (Date.now() - new Date(iso).getTime()) / 1000;
  if (seconds < 90) return "just now";
  if (seconds < 3600) return `${Math.round(seconds / 60)} min ago`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)} h ago`;
  return new Date(iso).toLocaleDateString();
}

export function HostPage() {
  const [data, setData] = useState(null);
  const [error, setError] = useState("");
  const [newInvite, setNewInvite] = useState(null);
  const [inviteForm, setInviteForm] = useState({
    label: "", expires_in_hours: 72, max_uses: 5, daily_limit: 40, allow_files: true, allow_code: false,
  });
  const [viewing, setViewing] = useState(null); // { username, sessions, history }
  const androidApp = useAndroidApp();

  const load = () => api.adminOverview().then(setData).catch((e) => setError(e.message));

  useEffect(() => {
    load();
    const timer = setInterval(load, 5000);
    return () => clearInterval(timer);
  }, []);

  async function act(action) {
    setError("");
    try {
      await action();
      await load();
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  async function createInvite(event) {
    event.preventDefault();
    setError("");
    try {
      setNewInvite(await api.createInvite({ ...inviteForm, daily_limit: Number(inviteForm.daily_limit), max_uses: Number(inviteForm.max_uses) }));
      load();
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  async function openMember(username) {
    setError("");
    try {
      const { sessions } = await api.memberSessions(username);
      setViewing({ username, sessions, history: null });
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  async function openHistory(sessionId) {
    try {
      const result = await api.memberHistory(viewing.username, sessionId);
      setViewing({ ...viewing, history: result.history });
    } catch (requestError) {
      setError(requestError.message);
    }
  }

  if (!data) return <main className="page panel"><Notice error={error} /><div className="loader">Loading…</div></main>;

  const { settings, gpu, queue, members, invites } = data;
  const guests = members.filter((member) => member.role !== "owner");
  const names = Object.fromEntries(members.map((member) => [member.username, member.name || member.username]));
  const isLocalhost = newInvite && /\/\/(localhost|127\.0\.0\.1)/.test(newInvite.url);

  return (
    <main className="page panel host-page">
      <header className="page-header">
        <div>
          <p className="eyebrow">HOST</p>
          <h1>Share your GPU with friends.</h1>
          <p className="muted">Invite people, set their limits, and pause sharing whenever you need the laptop.</p>
        </div>
        <span className="status-dot">{settings.sharing_paused ? "Sharing paused" : "Sharing on"}</span>
      </header>
      <Notice error={error} />

      <section className="host-grid">
        <div className="host-tile">
          <small>Sharing</small>
          <strong>{settings.sharing_paused ? "Paused" : "On"}</strong>
          <button className={settings.sharing_paused ? "primary" : "secondary"}
            onClick={() => act(() => api.adminSettings({ sharing_paused: !settings.sharing_paused }))}>
            {settings.sharing_paused ? "Resume sharing" : "Pause guests"}
          </button>
          <p className="muted">When paused, guests' messages wait. Yours still run.</p>
        </div>
        <div className="host-tile">
          <small>GPU</small>
          <strong>{gpu.temperature_c != null ? `${Math.round(gpu.temperature_c)} °C` : "No reading"}</strong>
          <p className="muted">
            {gpu.cooling ? `Cooling down: new jobs wait until ${gpu.resume_at_c} °C.` : `Jobs pause above ${gpu.pause_at_c} °C.`}
          </p>
        </div>
        <div className="host-tile">
          <small>Queue</small>
          <strong>{queue.running.length ? "Busy" : "Idle"} · {queue.waiting.length} waiting</strong>
          <p className="muted">
            {queue.running.map((job) => `${names[job.user_id] || job.user_id}: ${job.stage}`).join(" · ") || queue.hold_reason || "Nothing running."}
          </p>
        </div>
        <div className="host-tile">
          <small>Privacy</small>
          <strong>{settings.privacy_mode === "team" ? "Team mode" : "Private mode"}</strong>
          <button className="secondary" onClick={() => {
            const next = settings.privacy_mode === "team" ? "private" : "team";
            const warning = next === "team"
              ? "Switch to team mode? Every guest will be asked to accept that you can read their chats before they can send again."
              : "Switch to private mode? You will no longer be able to read guests' chats.";
            if (window.confirm(warning)) act(() => api.adminSettings({ privacy_mode: next }));
          }}>
            {settings.privacy_mode === "team" ? "Switch to private" : "Switch to team"}
          </button>
          <p className="muted">{settings.privacy_mode === "team" ? "You can read the chats of guests who accepted." : "You see usage, not content."}</p>
        </div>
      </section>

      <section className="pair-card">
        <div className="section-heading"><h2>Invite someone</h2></div>
        {newInvite ? (
          <div className="pair-qr">
            {newInvite.qr_svg && <div className="qr" dangerouslySetInnerHTML={{ __html: newInvite.qr_svg }} />}
            <div>
              <p>Send this link, or let them scan the code:</p>
              <code className="pair-url">{newInvite.url}</code>
              <p className="pair-code">Invite code: <strong>{newInvite.code}</strong></p>
              <p className="muted">Shown once. Works {newInvite.max_uses} time{newInvite.max_uses > 1 ? "s" : ""} until {new Date(newInvite.expires_at).toLocaleString()}.</p>
              {androidApp && (
                <p className="muted">
                  Android app for your friends: <code>{newInvite.url.split("/#")[0]}/app/android</code>. In the app they paste
                  the invite link (or share it to the app from WhatsApp).
                </p>
              )}
              {isLocalhost && <p className="notice error">This link only works on this computer. Set SOVEREIGN_PUBLIC_URL to your Tailscale address (see README).</p>}
              <div className="row-actions">
                <button className="secondary" onClick={() => navigator.clipboard?.writeText(newInvite.url)}>Copy link</button>
                {navigator.share && <button className="secondary" onClick={() => navigator.share({ title: "Join my Sovereign AI", url: newInvite.url })}>Share…</button>}
                <button className="text-button" onClick={() => setNewInvite(null)}>Done</button>
              </div>
            </div>
          </div>
        ) : (
          <form className="invite-form" onSubmit={createInvite}>
            <label>Who is it for?<input value={inviteForm.label} placeholder="e.g. Project group" onChange={(e) => setInviteForm({ ...inviteForm, label: e.target.value })} /></label>
            <label>Expires
              <select value={inviteForm.expires_in_hours} onChange={(e) => setInviteForm({ ...inviteForm, expires_in_hours: Number(e.target.value) })}>
                {EXPIRY_CHOICES.map(([hours, label]) => <option key={hours} value={hours}>{label}</option>)}
              </select>
            </label>
            <label>People<input type="number" min="1" max="100" value={inviteForm.max_uses} onChange={(e) => setInviteForm({ ...inviteForm, max_uses: e.target.value })} /></label>
            <label>Messages / day<input type="number" min="1" max="10000" value={inviteForm.daily_limit} onChange={(e) => setInviteForm({ ...inviteForm, daily_limit: e.target.value })} /></label>
            <label className="check-row"><input type="checkbox" checked={inviteForm.allow_files} onChange={(e) => setInviteForm({ ...inviteForm, allow_files: e.target.checked })} /> Photos &amp; files</label>
            <label className="check-row"><input type="checkbox" checked={inviteForm.allow_code} onChange={(e) => setInviteForm({ ...inviteForm, allow_code: e.target.checked })} /> Run code</label>
            <button className="primary">Create invite</button>
          </form>
        )}
        {invites.length > 0 && (
          <div className="invite-list">
            {invites.map((invite) => (
              <div className="artifact" key={invite.invite_id}>
                <div>
                  <strong>{invite.label} <span className={`tag ${invite.status.replace(" ", "-")}`}>{invite.status}</span></strong>
                  <small>…{invite.code_hint} · used {invite.uses}/{invite.max_uses} · {invite.daily_limit}/day · until {new Date(invite.expires_at).toLocaleDateString()}</small>
                </div>
                {invite.active && <button className="secondary" onClick={() => act(() => api.revokeInvite(invite.invite_id))}>Revoke</button>}
              </div>
            ))}
          </div>
        )}
      </section>

      <section>
        <div className="section-heading"><h2>People</h2><span>{guests.length}</span></div>
        {!guests.length && <p className="muted">Nobody has joined yet. Create an invite above.</p>}
        {guests.map((member) => (
          <div className={`artifact member-row ${member.disabled ? "disabled" : ""}`} key={member.username}>
            <div>
              <strong>{member.name || member.username} <span className="tag">{member.role}</span>{member.disabled && <span className="tag revoked">off</span>}</strong>
              <small>
                @{member.username} · {member.used_today}{member.role === "guest" ? `/${member.daily_limit ?? settings.guest_default_daily_limit}` : ""} today · {member.used_total} total · seen {ago(member.last_seen_at)}
              </small>
            </div>
            <div className="row-actions">
              {member.content_visible && <button className="secondary" onClick={() => openMember(member.username)}>View chats</button>}
              {member.role === "guest" && (
                <>
                  <button className="secondary" onClick={() => {
                    const value = window.prompt("Messages per day", member.daily_limit ?? settings.guest_default_daily_limit);
                    if (value) act(() => api.updateMember(member.username, { daily_limit: Number(value) }));
                  }}>Limit</button>
                  <button className="secondary" onClick={() => act(() => api.updateMember(member.username, { allow_files: !member.allow_files }))}>
                    {member.allow_files ? "Block uploads" : "Allow uploads"}
                  </button>
                </>
              )}
              <button className="secondary" onClick={() => act(() => api.updateMember(member.username, { disabled: !member.disabled }))}>
                {member.disabled ? "Turn on" : "Turn off"}
              </button>
              <button className="text-button danger" onClick={() => {
                if (window.confirm(`Delete ${member.username} and all their chats and files?`)) act(() => api.deleteMember(member.username));
              }}>Delete</button>
            </div>
          </div>
        ))}
      </section>

      {viewing && (
        <section className="viewer">
          <div className="section-heading">
            <h2>Chats of @{viewing.username}</h2>
            <button className="text-button" onClick={() => setViewing(null)}>Close</button>
          </div>
          <p className="muted">Visible because you are in team mode and this guest accepted it.</p>
          {!viewing.history ? (
            viewing.sessions.length ? viewing.sessions.map((session) => (
              <button className="artifact session-button" key={session.session_id} onClick={() => openHistory(session.session_id)}>
                <div><strong>{(session.first_message || "Empty chat").slice(0, 80)}</strong><small>{ago(session.last_activity)}</small></div>
              </button>
            )) : <p className="muted">No chats yet.</p>
          ) : (
            <div className="message-list">
              <button className="text-button" onClick={() => setViewing({ ...viewing, history: null })}>← All chats</button>
              {viewing.history.filter((item) => ["user", "assistant"].includes(item.role)).map((item, index) => (
                <article className={`message ${item.role}`} key={index}>
                  <div className="message-role">{item.role === "user" ? `@${viewing.username}` : "Sovereign AI"}</div>
                  <div className="message-content">{item.content}</div>
                </article>
              ))}
            </div>
          )}
        </section>
      )}
    </main>
  );
}
