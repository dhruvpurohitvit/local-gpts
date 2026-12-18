// When running via `npm run dev`, Vite proxies all /auth, /chat, etc. requests
// to http://127.0.0.1:8000 — so we use a relative base URL.
// The VITE_API_BASE_URL env var lets you override this for production builds
// where you may want to point directly at a deployed backend URL.
const API_BASE_URL = import.meta.env.VITE_API_BASE_URL || "";

async function request(path, options = {}) {
  // Pull out our custom flag before spreading into fetch — fetch rejects unknown keys
  // in strict environments and will log warnings in others.
  const { _skipAuthEvent, ...fetchOptions } = options;

  const response = await fetch(`${API_BASE_URL}${path}`, {
    credentials: "include",
    ...fetchOptions,
  });

  const contentType = response.headers.get("content-type") || "";
  const body = contentType.includes("application/json")
    ? await response.json()
    : await response.text();

  if (!response.ok) {
    let detail = typeof body === "object" ? body.detail : body;
    if (Array.isArray(detail)) {
      detail = detail.map((err) => err.msg || JSON.stringify(err)).join("; ");
    } else if (typeof detail === "object" && detail !== null) {
      detail = detail.message || JSON.stringify(detail);
    }
    if (response.status === 401 && !_skipAuthEvent) {
      // A protected endpoint rejected our session — the cookie has expired.
      // Notify the App so it can redirect to the login screen.
      window.dispatchEvent(new Event("sovereign-auth-expired"));
      throw new Error("Session expired. Please sign in again.");
    }
    throw new Error(detail || `Request failed (${response.status})`);
  }
  return body;
}

function formData(values) {
  const data = new FormData();
  Object.entries(values).forEach(([key, value]) => {
    if (value !== undefined && value !== null) {
      if (value instanceof File || value instanceof Blob) {
        data.append(key, value);
      } else {
        data.append(key, String(value));
      }
    }
  });
  return data;
}

export const api = {
  // Exposed for components that need to build direct download links.
  baseUrl: API_BASE_URL,

  root: () => request("/"),

  // Auth endpoints — expected to return 401 in some cases, so we skip the
  // sovereign-auth-expired event for them.
  authMe: () => request("/auth/me", { _skipAuthEvent: true }),
  login: (username, password) =>
    request("/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
      _skipAuthEvent: true,
    }),
  signup: (username, name, email, password) =>
    request("/auth/signup", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, name, email, password }),
      _skipAuthEvent: true,
    }),
  logout: () => request("/auth/logout", { method: "POST", _skipAuthEvent: true }),
  userSettings: () => request("/users/me/settings"),
  updateUserSettings: (values) => request("/users/me/settings", { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(values) }),
  changePassword: (currentPassword, newPassword) => request("/users/me/password", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }) }),

  // Session management
  sessions: () => request("/sessions"),
  newSession: () => request("/sessions/new", { method: "POST" }),

  // Chat history & artifacts
  history: (sessionId) => request(`/history/${encodeURIComponent(sessionId)}`),
  artifacts: (sessionId) => request(`/artifacts/${encodeURIComponent(sessionId)}`),
  downloadUrl: (sessionId, filename) =>
    `${API_BASE_URL}/download/${encodeURIComponent(sessionId)}/${encodeURIComponent(filename)}`,

  // First-run setup and phone pairing
  authStatus: () => request("/auth/status", { _skipAuthEvent: true }),
  pairStart: () => request("/pair/start", { method: "POST" }),
  pairRedeem: (code) =>
    request("/auth/pair", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code }),
      _skipAuthEvent: true,
    }),
  devices: () => request("/auth/devices"),
  revokeDevice: (id) => request(`/auth/devices/${encodeURIComponent(id)}`, { method: "DELETE" }),
  modelRoles: () => request("/models/roles"),

  // GPU job queue. submitJob returns at once; followJob streams each step
  // (server-sent events) and resumes from the last step after a reconnect.
  submitJob: ({ prompt, sessionId, modelId, temperature, numCtx, systemPrompt, file }) =>
    request("/jobs", {
      method: "POST",
      body: formData({
        prompt,
        session_id: sessionId,
        model_id: modelId,
        temperature,
        num_ctx: numCtx,
        system_prompt: systemPrompt,
        file,
      }),
    }),
  job: (jobId) => request(`/jobs/${encodeURIComponent(jobId)}`),
  jobs: () => request("/jobs"),
  cancelJob: (jobId) => request(`/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST" }),
  followJob: (jobId, onEvent) => {
    let lastIndex = -1;
    let source = null;
    let closed = false;
    let retryTimer = null;
    const open = () => {
      if (closed) return;
      source = new EventSource(
        `${API_BASE_URL}/jobs/${encodeURIComponent(jobId)}/events?after=${lastIndex + 1}`,
        { withCredentials: true }
      );
      source.onmessage = (message) => {
        const event = JSON.parse(message.data);
        if (event.type === "heartbeat") return;
        lastIndex = Math.max(lastIndex, event.index);
        onEvent(event);
        if (["done", "error", "cancelled"].includes(event.type)) stop();
      };
      // Phones drop connections when the screen locks or signal changes:
      // reconnect and continue from the last step we saw.
      source.onerror = () => {
        source.close();
        if (!closed) retryTimer = setTimeout(open, 2000);
      };
    };
    const stop = () => {
      closed = true;
      clearTimeout(retryTimer);
      source?.close();
    };
    open();
    return stop;
  },

  // Chat (synchronous; kept for simple clients and scripts)
  chat: ({ prompt, sessionId, modelId, temperature, numCtx, systemPrompt, file, signal }) =>
    request("/chat", {
      method: "POST",
      body: formData({
        prompt,
        session_id: sessionId,
        model_id: modelId,
        temperature,
        num_ctx: numCtx,
        system_prompt: systemPrompt,
        file,
      }),
      signal,
    }),

  // Model management
  models: () => request("/models/list"),
  searchModels: (query, token) =>
    request(
      `/models/search?q=${encodeURIComponent(query)}&hf_token=${encodeURIComponent(token || "")}`
    ),
  modelFiles: (repoId, token) =>
    request(
      `/models/files?repo_id=${encodeURIComponent(repoId)}&hf_token=${encodeURIComponent(
        token || ""
      )}`
    ),
  startDownload: (repoId, filename, token) =>
    request("/models/download", {
      method: "POST",
      body: formData({ repo_id: repoId, filename, hf_token: token }),
    }),
  downloadProgress: (downloadId) =>
    request(`/models/download/progress/${encodeURIComponent(downloadId)}`),
  downloadedModels: () => request("/models/downloaded"),
  pullModel: (modelName) =>
    request("/models/pull", { method: "POST", body: formData({ model_name: modelName }) }),
  loadModel: (filename) =>
    request("/models/load", { method: "POST", body: formData({ filename }) }),

  // Projects
  projects: () => request("/projects"),
  createProject: (name, description) =>
    request("/projects", { method: "POST", body: formData({ name, description }) }),

  // Joining with an invite, and what the signed-in person may do
  invitePreview: (code) => request(`/auth/invite/${encodeURIComponent(code)}`, { _skipAuthEvent: true }),
  join: (values) =>
    request("/auth/join", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(values),
      _skipAuthEvent: true,
    }),
  access: () => request("/me/access"),
  consent: () => request("/me/consent", { method: "POST" }),
  deleteMe: () => request("/me", { method: "DELETE" }),

  appInfo: () => request("/app/info", { _skipAuthEvent: true }),
  androidAppUrl: `${API_BASE_URL}/app/android`,

  // Host dashboard (owner only)
  adminOverview: () => request("/admin/overview"),
  adminSettings: (values) => request("/admin/settings", { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(values) }),
  createInvite: (values) => request("/admin/invites", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(values) }),
  revokeInvite: (id) => request(`/admin/invites/${encodeURIComponent(id)}`, { method: "DELETE" }),
  updateMember: (username, values) => request(`/admin/members/${encodeURIComponent(username)}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify(values) }),
  deleteMember: (username) => request(`/admin/members/${encodeURIComponent(username)}`, { method: "DELETE" }),
  memberSessions: (username) => request(`/admin/members/${encodeURIComponent(username)}/sessions`),
  memberHistory: (username, sessionId) => request(`/admin/members/${encodeURIComponent(username)}/history/${encodeURIComponent(sessionId)}`),

  // System
  sentry: () => request("/sentry/status"),
  gpu: () => request("/system/gpu"),
};
