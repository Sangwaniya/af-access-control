import type {
  CommandKpiBoxKey,
  CommandKpiDrilldownResponse,
  EdgeHardwareCapabilitiesResponse,
  EdgeWorkstationSetupProfileRequest,
  EdgeWorkstationSetupProfileResponse,
  IdentityDetailResponse,
  LivingInCutoffUpdateRequest,
  LivingInLeaveRequest,
  LivingInManualPresenceRequest,
  LivingInTrackerResponse,
  NavigationShortcutResponse,
  NavigationShortcutUpsertRequest,
  PassCardTemplateCreateRequest,
  PassCardTemplateResponse,
  PassCardTemplateUpdateRequest,
  RfidDailyResetResponse,
  ServerDiscoveryInfoResponse,
  StationUnitCreateRequest,
  StationUnitResponse,
  SystemLogsPageResponse,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;

  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

const TOKEN_STORAGE_KEY = "afs_sulur_operator_token";
const KIOSK_TOKEN_PREFIX = "afs_sulur_kiosk_token:";

export function getStoredOperatorToken(): string | null {
  try {
    return window.sessionStorage.getItem(TOKEN_STORAGE_KEY);
  } catch {
    return null;
  }
}

export function setStoredOperatorToken(token: string | null): void {
  try {
    if (token === null) {
      window.sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    } else {
      window.sessionStorage.setItem(TOKEN_STORAGE_KEY, token);
    }
  } catch {
    // Ignore storage unavailability in constrained browser contexts
  }
}

export function getStoredKioskToken(gateId: string): string | null {
  try {
    return window.sessionStorage.getItem(
      `${KIOSK_TOKEN_PREFIX}${gateId.trim().toUpperCase()}`
    );
  } catch {
    return null;
  }
}

export function setStoredKioskToken(gateId: string, token: string | null): void {
  const key = `${KIOSK_TOKEN_PREFIX}${gateId.trim().toUpperCase()}`;
  try {
    if (token === null) {
      window.sessionStorage.removeItem(key);
    } else {
      window.sessionStorage.setItem(key, token);
    }
  } catch {
    // Ignore storage unavailability
  }
}

export interface ApiRequestOptions {
  method?: "GET" | "POST" | "PUT" | "PATCH" | "DELETE";
  body?: unknown;
  token?: string | null;
  approverTicket?: string | null;
  params?: Record<string, string | number | boolean | null | undefined>;
}

function buildUrl(
  path: string,
  params?: Record<string, string | number | boolean | null | undefined>
): string {
  if (!params) {
    return path;
  }
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && String(value) !== "") {
      search.set(key, String(value));
    }
  }
  const qs = search.toString();
  return qs ? `${path}?${qs}` : path;
}

function formatErrorDetail(payload: unknown, fallbackStatus: number): string {
  if (typeof payload === "string" && payload.trim()) {
    return payload;
  }
  if (payload && typeof payload === "object" && "detail" in payload) {
    const detail = (payload as { detail: unknown }).detail;
    if (typeof detail === "string") {
      return detail;
    }
    if (Array.isArray(detail)) {
      return detail
        .map((item) => {
          if (item && typeof item === "object" && "msg" in item) {
            const loc = Array.isArray((item as { loc?: unknown }).loc)
              ? ((item as { loc: unknown[] }).loc.join(".") + ": ")
              : "";
            return `${loc}${String((item as { msg: unknown }).msg)}`;
          }
          return JSON.stringify(item);
        })
        .join("; ");
    }
  }
  return `Request failed with status ${fallbackStatus}`;
}

async function performRequest(
  path: string,
  options: ApiRequestOptions = {}
): Promise<Response> {
  const {
    method = "GET",
    body,
    token = getStoredOperatorToken(),
    approverTicket,
    params,
  } = options;
  const headers: Record<string, string> = {};
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  if (approverTicket) {
    headers["X-Approver-Biometric-Ticket"] = approverTicket;
  }
  let serializedBody: string | undefined;
  if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    serializedBody = JSON.stringify(body);
  }

  let response: Response;
  try {
    response = await fetch(buildUrl(path, params), {
      method,
      headers,
      body: serializedBody,
    });
  } catch {
    throw new ApiError(
      0,
      "Core Server unreachable (offline LAN or connection interrupted)"
    );
  }

  if (!response.ok) {
    let parsed: unknown = null;
    try {
      parsed = await response.json();
    } catch {
      try {
        parsed = await response.text();
      } catch {
        parsed = null;
      }
    }
    throw new ApiError(
      response.status,
      formatErrorDetail(parsed, response.status)
    );
  }
  return response;
}

export async function apiRequest<T>(
  path: string,
  options: ApiRequestOptions = {}
): Promise<T> {
  const response = await performRequest(path, options);
  return (await response.json()) as T;
}

export async function apiRequestText(
  path: string,
  options: ApiRequestOptions = {}
): Promise<string> {
  const response = await performRequest(path, options);
  return await response.text();
}

export async function apiRequestBlob(
  path: string,
  options: ApiRequestOptions = {}
): Promise<Blob> {
  const response = await performRequest(path, options);
  return await response.blob();
}

export function buildGateWallWsUrl(gateId: string, token: string | null): string {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  const normalizedGate = encodeURIComponent(gateId.trim().toUpperCase());
  const base = `${protocol}//${window.location.host}/ws/gates/${normalizedGate}/wall`;
  if (!token) {
    return base;
  }
  return `${base}?token=${encodeURIComponent(token)}`;
}

export function buildCommandLiveWsUrl(token: string | null): string {
  const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
  const base = `${protocol}//${window.location.host}/ws/command/live`;
  if (!token) {
    return base;
  }
  return `${base}?token=${encodeURIComponent(token)}`;
}

export interface EdgeHardwareEndpoint {
  baseUrl: string;
  capabilities: EdgeHardwareCapabilitiesResponse;
}

function isEdgeHardwareCapabilities(
  payload: unknown
): payload is EdgeHardwareCapabilitiesResponse {
  if (!payload || typeof payload !== "object") {
    return false;
  }
  const obj = payload as Record<string, unknown>;
  return (
    typeof obj.workstation_code === "string" &&
    obj.workstation_code.length > 0 &&
    typeof obj.qr_reader_enabled === "boolean" &&
    typeof obj.adb_ba_enabled === "boolean" &&
    typeof obj.anpr_enabled === "boolean"
  );
}

export async function fetchEdgeHardwareCapabilities(
  token: string | null = getStoredOperatorToken()
): Promise<EdgeHardwareEndpoint | null> {
  const candidates: string[] = [""];
  const configuredEdge = (
    import.meta.env.VITE_EDGE_AGENT_URL as string | undefined
  )
    ?.trim()
    .replace(/\/+$/, "");
  if (configuredEdge && configuredEdge !== window.location.origin) {
    candidates.push(configuredEdge);
  }

  for (const baseUrl of candidates) {
    try {
      const caps = await apiRequest<unknown>(
        `${baseUrl}/api/v1/edge/hardware/capabilities`,
        { token }
      );
      if (isEdgeHardwareCapabilities(caps)) {
        return { baseUrl, capabilities: caps };
      }
    } catch {
      // Try next workstation origin or fall back cleanly to standalone mode
    }
  }
  return null;
}

export async function edgeHardwareRequest<T>(
  baseUrl: string,
  path: string,
  options: ApiRequestOptions = {}
): Promise<T> {
  const normalizedBase = baseUrl.replace(/\/+$/, "");
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  return await apiRequest<T>(`${normalizedBase}${normalizedPath}`, options);
}

export function buildEdgeHardwareWsUrl(
  baseUrl: string,
  token: string | null
): string {
  const normalizedBase = baseUrl.replace(/\/+$/, "");
  const resolved = normalizedBase
    ? new URL(normalizedBase, window.location.origin)
    : window.location;
  const wsProtocol = resolved.protocol === "https:" ? "wss:" : "ws:";
  const url = `${wsProtocol}//${resolved.host}/ws/edge/hardware/events`;
  if (!token) {
    return url;
  }
  return `${url}?token=${encodeURIComponent(token)}`;
}

export function formatIstTimestamp(isoStr: string | null | undefined): string {
  if (!isoStr) {
    return "—";
  }
  const date = new Date(isoStr);
  if (Number.isNaN(date.getTime())) {
    return isoStr;
  }
  try {
    return (
      new Intl.DateTimeFormat("en-IN", {
        timeZone: "Asia/Kolkata",
        year: "numeric",
        month: "short",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
        hourCycle: "h23",
      }).format(date) + " IST"
    );
  } catch {
    return date.toISOString();
  }
}

export function formatValidityWindow24h(
  validFrom: string,
  validFromTime: string | null | undefined,
  validUntil: string,
  validUntilTime: string | null | undefined
): string {
  const fromTime = (validFromTime ?? "00:00").slice(0, 5);
  const untilTime = (validUntilTime ?? "23:59").slice(0, 5);
  return `${validFrom} ${fromTime} → ${validUntil} ${untilTime}`;
}

export async function fileToBase64(file: File): Promise<string> {
  const buf = await file.arrayBuffer();
  const bytes = new Uint8Array(buf);
  let binary = "";
  const chunkSize = 0x8000;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
}

export function triggerJsonDownload(filename: string, payload: unknown): void {
  const jsonText = JSON.stringify(payload, null, 2);
  const blob = new Blob([jsonText], { type: "application/json" });
  triggerBlobDownload(filename, blob);
}

export function triggerBlobDownload(filename: string, blob: Blob): void {
  const objectUrl = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = objectUrl;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(objectUrl);
}

export async function fetchAuthorizedImageDataUrl(
  path: string,
  token: string | null = getStoredOperatorToken()
): Promise<string | null> {
  try {
    const blob = await apiRequestBlob(path, { token });
    return await new Promise<string | null>((resolve) => {
      const reader = new FileReader();
      reader.onload = () => {
        resolve(typeof reader.result === "string" ? reader.result : null);
      };
      reader.onerror = () => resolve(null);
      reader.readAsDataURL(blob);
    });
  } catch {
    return null;
  }
}

export async function fetchLivingInTracker(
  params?: { search?: string; presence_state?: string },
  token: string | null = getStoredOperatorToken()
): Promise<LivingInTrackerResponse> {
  return await apiRequest<LivingInTrackerResponse>("/api/v1/command/living-in", {
    token,
    params,
  });
}

export async function setLivingInLeave(
  identityId: string,
  body: LivingInLeaveRequest,
  token: string | null = getStoredOperatorToken()
): Promise<IdentityDetailResponse> {
  return await apiRequest<IdentityDetailResponse>(
    `/api/v1/command/living-in/${encodeURIComponent(identityId)}/leave`,
    { method: "POST", body, token }
  );
}

export async function clearLivingInLeave(
  identityId: string,
  token: string | null = getStoredOperatorToken()
): Promise<IdentityDetailResponse> {
  return await apiRequest<IdentityDetailResponse>(
    `/api/v1/command/living-in/${encodeURIComponent(identityId)}/leave`,
    { method: "DELETE", token }
  );
}

export async function setLivingInManualPresence(
  identityId: string,
  body: LivingInManualPresenceRequest,
  token: string | null = getStoredOperatorToken()
): Promise<IdentityDetailResponse> {
  return await apiRequest<IdentityDetailResponse>(
    `/api/v1/command/living-in/${encodeURIComponent(identityId)}/manual-presence`,
    { method: "POST", body, token }
  );
}

export async function updateLivingInCutoff(
  body: LivingInCutoffUpdateRequest,
  token: string | null = getStoredOperatorToken()
): Promise<{ cutoff_time_ist: string }> {
  return await apiRequest<{ cutoff_time_ist: string }>(
    "/api/v1/command/living-in/cutoff",
    { method: "PUT", body, token }
  );
}

export async function fetchCommandKpiDrilldown(
  boxKey: CommandKpiBoxKey,
  params?: { unit_or_org?: string; residency_type?: string },
  token: string | null = getStoredOperatorToken()
): Promise<CommandKpiDrilldownResponse> {
  return await apiRequest<CommandKpiDrilldownResponse>(
    "/api/v1/command/kpi-drilldown",
    { token, params: { box_key: boxKey, ...params } }
  );
}

export async function downloadCommandReport(
  format: "pdf" | "docx" | "xlsx",
  params?: {
    kind?: "evacuation" | "living_in" | "logs";
    exclude_quarter_residents?: boolean;
    residency_type?: string;
    unit_or_org?: string;
    gate_id?: string;
    name?: string;
    decision?: string;
    from_time?: string;
    to_time?: string;
  },
  token: string | null = getStoredOperatorToken()
): Promise<void> {
  const kind = params?.kind ?? "logs";
  const blob = await apiRequestBlob("/api/v1/command/reports/export", {
    token,
    params: { ...params, kind, export_format: format },
  });
  triggerBlobDownload(`afs-sulur-${kind}.${format}`, blob);
}

export async function downloadUniversalSearchExport(
  format: "pdf" | "docx" | "xlsx",
  params?: {
    q?: string;
    category?: string;
    status?: string;
    gate_id?: string;
    unit_or_org?: string;
    residency_type?: string;
    presence_state?: string;
    template_key?: string;
    field_key?: string;
    field_value?: string;
  },
  token: string | null = getStoredOperatorToken()
): Promise<void> {
  const blob = await apiRequestBlob("/api/v1/search/export", {
    token,
    params: { ...params, export_format: format },
  });
  triggerBlobDownload(`afs-sulur-search.${format}`, blob);
}

export async function listStationUnits(
  token: string | null = getStoredOperatorToken()
): Promise<StationUnitResponse[]> {
  return await apiRequest<StationUnitResponse[]>("/api/v1/forms/units", {
    token,
  });
}

export async function createStationUnit(
  body: StationUnitCreateRequest,
  token: string | null = getStoredOperatorToken()
): Promise<StationUnitResponse> {
  return await apiRequest<StationUnitResponse>("/api/v1/forms/units", {
    method: "POST",
    body,
    token,
  });
}

export async function runVisitorRfidDailyReset(
  token: string | null = getStoredOperatorToken()
): Promise<RfidDailyResetResponse> {
  return await apiRequest<RfidDailyResetResponse>(
    "/api/v1/visitors/rfid-cards/daily-reset",
    { method: "POST", token }
  );
}

export async function listPassCardTemplates(
  includeInactive = false,
  token: string | null = getStoredOperatorToken()
): Promise<PassCardTemplateResponse[]> {
  return await apiRequest<PassCardTemplateResponse[]>(
    "/api/v1/pass-cards/templates",
    {
      token,
      params: includeInactive ? { include_inactive: true } : undefined,
    }
  );
}

export async function createPassCardTemplate(
  body: PassCardTemplateCreateRequest,
  token: string | null = getStoredOperatorToken()
): Promise<PassCardTemplateResponse> {
  return await apiRequest<PassCardTemplateResponse>(
    "/api/v1/pass-cards/templates",
    { method: "POST", body, token }
  );
}

export async function updatePassCardTemplate(
  templateKey: string,
  body: PassCardTemplateUpdateRequest,
  token: string | null = getStoredOperatorToken()
): Promise<PassCardTemplateResponse> {
  return await apiRequest<PassCardTemplateResponse>(
    `/api/v1/pass-cards/templates/${encodeURIComponent(templateKey)}`,
    { method: "PUT", body, token }
  );
}

export async function resetPassCardTemplate(
  templateKey: string,
  token: string | null = getStoredOperatorToken()
): Promise<PassCardTemplateResponse> {
  return await apiRequest<PassCardTemplateResponse>(
    `/api/v1/pass-cards/templates/${encodeURIComponent(templateKey)}/reset`,
    { method: "POST", token }
  );
}

export async function deletePassCardTemplate(
  templateKey: string,
  token: string | null = getStoredOperatorToken()
): Promise<{ template_key: string; deleted: boolean }> {
  return await apiRequest<{ template_key: string; deleted: boolean }>(
    `/api/v1/pass-cards/templates/${encodeURIComponent(templateKey)}`,
    { method: "DELETE", token }
  );
}

export function buildLocalOriginUrl(host: string, path = "/"): string {
  const protocol =
    typeof window !== "undefined" && window.location?.protocol
      ? window.location.protocol
      : "https:";
  const cleanHost = host.trim().replace(/^\/+|\/+$/g, "");
  const cleanPath = path.startsWith("/") ? path : `/${path}`;
  return `${protocol}//${cleanHost}${cleanPath}`;
}

export async function fetchDiscoveryInfo(): Promise<ServerDiscoveryInfoResponse> {
  return await apiRequest<ServerDiscoveryInfoResponse>(
    "/api/v1/system/discovery-info",
    { token: null }
  );
}

export async function listNavigationShortcuts(
  token: string | null = getStoredOperatorToken()
): Promise<NavigationShortcutResponse[]> {
  return await apiRequest<NavigationShortcutResponse[]>("/api/v1/shortcuts", {
    token,
  });
}

export async function upsertNavigationShortcut(
  body: NavigationShortcutUpsertRequest,
  token: string | null = getStoredOperatorToken()
): Promise<NavigationShortcutResponse> {
  return await apiRequest<NavigationShortcutResponse>("/api/v1/shortcuts", {
    method: "PUT",
    body,
    token,
  });
}

export async function deleteNavigationShortcut(
  slug: string,
  token: string | null = getStoredOperatorToken()
): Promise<{ slug: string; deleted: boolean }> {
  return await apiRequest<{ slug: string; deleted: boolean }>(
    `/api/v1/shortcuts/${encodeURIComponent(slug)}`,
    { method: "DELETE", token }
  );
}

export async function fetchSystemLogs(
  params?: { level?: string; search?: string; limit?: number; include_journal?: boolean },
  token: string | null = getStoredOperatorToken()
): Promise<SystemLogsPageResponse> {
  return await apiRequest<SystemLogsPageResponse>("/api/v1/audit/system-logs", {
    token,
    params,
  });
}

export async function fetchEdgeSystemLogs(
  baseUrl: string,
  params?: { level?: string; search?: string; limit?: number },
  token: string | null = getStoredOperatorToken()
): Promise<SystemLogsPageResponse> {
  return await edgeHardwareRequest<SystemLogsPageResponse>(
    baseUrl,
    "/api/v1/edge/system-logs",
    { token, params }
  );
}

export async function fetchEdgeSetupProfile(
  baseUrl: string,
  token: string | null = getStoredOperatorToken()
): Promise<EdgeWorkstationSetupProfileResponse> {
  return await edgeHardwareRequest<EdgeWorkstationSetupProfileResponse>(
    baseUrl,
    "/api/v1/edge/setup/profile",
    { token }
  );
}

export async function updateEdgeSetupProfile(
  baseUrl: string,
  body: EdgeWorkstationSetupProfileRequest,
  token: string | null = getStoredOperatorToken()
): Promise<EdgeWorkstationSetupProfileResponse> {
  return await edgeHardwareRequest<EdgeWorkstationSetupProfileResponse>(
    baseUrl,
    "/api/v1/edge/setup/profile",
    { method: "PUT", body, token }
  );
}
