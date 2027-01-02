import type { ChartData, ChatMessage, Dashboard, DashboardSummary, Dataset, DatasetPreview, DatasetUnderstanding, WorkflowRun } from "../types";

export type LiveConnection = { id: number; name: string; allowed_tables: string[] };
export type LiveAnswer = { answer: string; sql: string; row_count: number; rows: Record<string, unknown>[]; schema: unknown[] };

const API_URL = import.meta.env.VITE_API_URL ?? "http://localhost:8000";

export const SIGNED_OUT = "text2bi:signed-out";
export type Account = { email: string };
export type AiSettingsState = {
  providers: { id: string; name: string }[];
  own: { provider: string; model: string } | null;
  shared_available: boolean;
};

class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

const RUN_LIMIT = 15 * 60 * 1000;
const QUIET_LIMIT = 30 * 1000;

/** Follow a run over server-sent events. Resolves to null when the connection can't be used. */
function followRun(runId: string, onUpdate: (run: WorkflowRun) => void): Promise<WorkflowRun | null> {
  if (typeof EventSource === "undefined") return Promise.resolve(null);
  return new Promise((resolve) => {
    const source = new EventSource(`${API_URL}/workflow_runs/${runId}/events`, { withCredentials: true });
    let failures = 0;
    let quiet = 0;
    const finish = (run: WorkflowRun | null) => {
      window.clearTimeout(quiet);
      window.clearTimeout(limit);
      source.close();
      resolve(run);
    };
    const limit = window.setTimeout(() => finish(null), RUN_LIMIT);
    const alive = () => {
      failures = 0;
      window.clearTimeout(quiet);
      quiet = window.setTimeout(() => finish(null), QUIET_LIMIT);
    };
    quiet = window.setTimeout(() => finish(null), QUIET_LIMIT);
    source.addEventListener("ping", alive);
    source.onmessage = (event) => {
      alive();
      const run = JSON.parse(event.data) as WorkflowRun;
      onUpdate(run);
      if (run.status === "completed" || run.status === "failed") finish(run);
    };
    source.onerror = () => {
      failures += 1;
      if (source.readyState === EventSource.CLOSED || failures >= 3) finish(null);
    };
  });
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_URL}${path}`, { credentials: "include", ...init });
  if (response.status === 401 && path !== "/auth/login" && path !== "/auth/me") window.dispatchEvent(new Event(SIGNED_OUT));
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: "Something went wrong." }));
    throw new ApiError(response.status, typeof body.detail === "string" ? body.detail : "Please check what you entered.");
  }
  if (response.status === 204) return undefined as T;
  return response.json();
}

export const api = {
  me() {
    return request<Account>("/auth/me");
  },
  signIn(mode: "login" | "register", email: string, password: string) {
    return request<Account>(`/auth/${mode}`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email, password }),
    });
  },
  signOut() {
    return request<void>("/auth/logout", { method: "POST" });
  },
  config() {
    return request<{ hosted_demo: boolean; keep_days: number | null }>("/config");
  },
  aiSettings() {
    return request<AiSettingsState>("/ai_settings");
  },
  aiModels(provider: string, key: string) {
    return request<{ models: string[] }>("/ai_settings/models", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ provider, key }),
    });
  },
  saveAiKey(provider: string, key: string, model: string) {
    return request<AiSettingsState>("/ai_settings", {
      method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ provider, key, model }),
    });
  },
  removeAiKey() {
    return request<AiSettingsState>("/ai_settings", { method: "DELETE" });
  },
  addSample() {
    return request<Dataset>("/datasets/sample", { method: "POST" });
  },
  liveConnections() {
    return request<LiveConnection[]>("/live_connections");
  },
  createLiveConnection(payload: { name: string; database_url: string; allowed_tables: string[] }) {
    return request<LiveConnection>("/live_connections", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
    });
  },
  askLive(connectionId: number, question: string) {
    return request<LiveAnswer>(`/live_connections/${connectionId}/ask`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ question }),
    });
  },
  deleteLiveConnection(connectionId: number) {
    return request<void>(`/live_connections/${connectionId}`, { method: "DELETE" });
  },
  datasets() {
    return request<Dataset[]>("/datasets");
  },
  dashboards() {
    return request<{ dashboards: DashboardSummary[] }>("/dashboards");
  },
  dataset(datasetId: number) {
    return request<Dataset>(`/datasets/${datasetId}`);
  },
  datasetUnderstanding(datasetId: number) {
    return request<DatasetUnderstanding>(`/datasets/${datasetId}/understanding`);
  },
  datasetPreview(datasetId: number, tableId?: string) {
    const params = new URLSearchParams({ limit: "25" });
    if (tableId) params.set("table_id", tableId);
    return request<DatasetPreview>(`/datasets/${datasetId}/preview?${params}`);
  },
  replaceDataset(datasetId: number, files: File[]) {
    const body = new FormData();
    files.forEach((file) => body.append("files", file));
    return request<Dataset>(`/datasets/${datasetId}/replace`, { method: "POST", body });
  },
  connectDatabase(payload: { database_url: string; table_name: string; schema_name?: string; dataset_name?: string }) {
    return request<Dataset>("/connect_database", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
  },
  connectCuratedTlc(table: "tlc_daily" | "tlc_pickup_zone") {
    return request<Dataset>(`/datasets/connect_curated_tlc?table=${table}`, { method: "POST" });
  },
  upload(files: File[]) {
    const body = new FormData();
    files.forEach((file) => body.append("files", file));
    return request<Dataset>("/upload_dataset", { method: "POST", body });
  },
  uploadLogo(file: File) {
    const body = new FormData();
    body.append("file", file);
    return request<{ logo_url: string }>("/upload_logo", { method: "POST", body });
  },
  generate(datasetId: number, businessRequest: string, logoUrl?: string, userPreferences?: string) {
    return request<{ dashboard_id: number; dashboard: Dashboard }>("/generate_dashboard", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        dataset_id: datasetId,
        business_request: businessRequest,
        logo_url: logoUrl || null,
        user_preferences: userPreferences || null,
      }),
    });
  },
  startGenerate(datasetId: number, businessRequest: string, logoUrl?: string) {
    return request<WorkflowRun>("/workflow_runs/generate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        dataset_id: datasetId,
        business_request: businessRequest,
        logo_url: logoUrl || null,
      }),
    });
  },
  startRefinement(dashboardId: number, message: string) {
    return request<WorkflowRun>(`/dashboards/${dashboardId}/workflow_runs`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message }),
    });
  },
  workflowRun(runId: string) {
    return request<WorkflowRun>(`/workflow_runs/${runId}`);
  },
  dashboard(dashboardId: number) {
    return request<{ dashboard_id: number; dashboard: Dashboard }>(`/dashboards/${dashboardId}`);
  },
  async waitForRun(runId: string, onUpdate: (run: WorkflowRun) => void) {
    const deadline = Date.now() + RUN_LIMIT;
    let run = await followRun(runId, onUpdate);
    let lastAnswer = Date.now();
    while (Date.now() < deadline) {
      if (run?.status === "completed") return run;
      if (run?.status === "failed") throw new Error(run.error || "The AI workflow failed.");
      // Live updates aren't available here, so ask instead. Keep asking through a short restart.
      if (run) await new Promise((resolve) => window.setTimeout(resolve, 1000));
      try {
        run = await this.workflowRun(runId);
        lastAnswer = Date.now();
        onUpdate(run);
      } catch (error) {
        const restarting = !(error instanceof ApiError) || error.status >= 500;
        if (!restarting || Date.now() - lastAnswer > 60 * 1000) throw error;
        await new Promise((resolve) => window.setTimeout(resolve, 2000));
      }
    }
    throw new Error("The workflow exceeded 15 minutes and was stopped in the UI.");
  },
  save(dashboardId: number, dashboard: Dashboard) {
    return request<{ dashboard_id: number; dashboard: Dashboard }>("/modify_dashboard", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dashboard_id: dashboardId, dashboard }),
    });
  },
  modify(dashboardId: number, instruction: string) {
    return request<{ dashboard_id: number; dashboard: Dashboard }>("/modify_dashboard", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dashboard_id: dashboardId, instruction }),
    });
  },
  chat(dashboardId: number, message: string) {
    return request<{ dashboard_id: number; message: string; dashboard: Dashboard }>(`/dashboards/${dashboardId}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message }),
    });
  },
  messages(dashboardId: number) {
    return request<{ messages: ChatMessage[] }>(`/dashboards/${dashboardId}/messages`);
  },
  downloadUrl(dashboardId: number) {
    return `${API_URL}/dashboards/${dashboardId}/download`;
  },
  answerUrl(dashboardId: number, download = false) {
    return `${API_URL}/dashboards/${dashboardId}/answer${download ? "?download=true" : ""}`;
  },
  query(datasetId: number, query: Dashboard["components"][number]["query"], filters: Record<string, string> = {}) {
    const params = new URLSearchParams({
      dataset_id: String(datasetId),
      table_id: query.table_id || "main",
      metric: query.metric,
      aggregation: query.aggregation,
      sort: query.sort,
      limit: String(query.limit),
    });
    if (query.group_by) params.set("group_by", query.group_by);
    Object.entries(filters).filter(([, value]) => value).forEach(([qualifiedField, value]) => {
      const [tableId, ...fieldParts] = qualifiedField.split(".");
      if (tableId !== (query.table_id || "main")) return;
      params.append("filter_field", fieldParts.join("."));
      params.append("filter_value", value);
    });
    return request<ChartData>(`/query?${params}`);
  },
  filterOptions(datasetId: number, tableId: string, field: string) {
    const params = new URLSearchParams({ dataset_id: String(datasetId), table_id: tableId, field });
    return request<{ options: string[] }>(`/filter_options?${params}`);
  },
};
