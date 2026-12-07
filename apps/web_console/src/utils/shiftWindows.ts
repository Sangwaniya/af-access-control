import {
  createISOTimeString,
  type ISOTimeString,
} from "@astryxdesign/core/utils";
import {
  STATION_GATES,
  type GateAccessWindowResponse,
  type GatePermissionInput,
  type GatePermissionView,
} from "../api/types";

export interface SavedShiftDefinition {
  code: string;
  displayName: string;
  startTime: string; // HH:MM
  endTime: string; // HH:MM
  weekdays: number[]; // 0=Mon..6=Sun
  allowedGateIds: string[];
  isBuiltInPreset: boolean;
  createdAt?: string;
}

export interface LocalShiftScheduleEntry {
  code: string;
  displayName: string;
  startTime: string;
  endTime: string;
}

export const CUSTOM_SHIFTS_STORAGE_KEY = "afs_sulur_saved_shifts_v1";
export const LOCAL_PREFIX = "@local:";

export const BUILT_IN_SHIFT_PRESETS: SavedShiftDefinition[] = [
  {
    code: "SHIFT_A_MORNING",
    displayName: "Morning Watch (Shift A)",
    startTime: "06:00",
    endTime: "14:00",
    weekdays: [0, 1, 2, 3, 4, 5, 6],
    allowedGateIds: [...STATION_GATES],
    isBuiltInPreset: true,
  },
  {
    code: "SHIFT_B_AFTERNOON",
    displayName: "Afternoon Watch (Shift B)",
    startTime: "14:00",
    endTime: "22:00",
    weekdays: [0, 1, 2, 3, 4, 5, 6],
    allowedGateIds: [...STATION_GATES],
    isBuiltInPreset: true,
  },
  {
    code: "SHIFT_C_NIGHT",
    displayName: "Night Watch (Shift C)",
    startTime: "22:00",
    endTime: "06:00",
    weekdays: [0, 1, 2, 3, 4, 5, 6],
    allowedGateIds: [...STATION_GATES],
    isBuiltInPreset: true,
  },
  {
    code: "STATION_GEN_DUTY",
    displayName: "General Station Duty",
    startTime: "08:00",
    endTime: "17:30",
    weekdays: [0, 1, 2, 3, 4, 5],
    allowedGateIds: [...STATION_GATES],
    isBuiltInPreset: true,
  },
  {
    code: "DOMESTIC_DAY_SHIFT",
    displayName: "Domestic & Worker Daytime",
    startTime: "06:00",
    endTime: "20:00",
    weekdays: [0, 1, 2, 3, 4, 5, 6],
    allowedGateIds: ["G1_TRICHY", "G2_MAIN", "G3_KADAMPADI", "G6_WELFARE"],
    isBuiltInPreset: true,
  },
  {
    code: "KV_SCHOOL_HOURS",
    displayName: "KV School Pick & Drop",
    startTime: "07:00",
    endTime: "15:30",
    weekdays: [0, 1, 2, 3, 4, 5],
    allowedGateIds: ["G1_TRICHY", "G2_MAIN", "G4_KV_SCHOOL"],
    isBuiltInPreset: true,
  },
];

export const WEEKDAY_LABELS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"] as const;

export function toIsoTimeString(
  val: string | null | undefined,
  fallback = "08:00"
): ISOTimeString | undefined {
  const clean = (val ?? "").trim().slice(0, 5);
  return (
    createISOTimeString(clean) ?? createISOTimeString(fallback) ?? undefined
  );
}

export function generateShiftCode(displayName: string): string {
  const base = displayName
    .trim()
    .toUpperCase()
    .replace(/[^A-Z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .slice(0, 28);
  return base || `SHIFT_${Date.now().toString(36).toUpperCase()}`;
}

export function readCustomShifts(): SavedShiftDefinition[] {
  try {
    const raw = window.localStorage.getItem(CUSTOM_SHIFTS_STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw) as unknown;
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter(
        (item): item is SavedShiftDefinition =>
          typeof item === "object" &&
          item !== null &&
          typeof (item as SavedShiftDefinition).code === "string" &&
          typeof (item as SavedShiftDefinition).displayName === "string" &&
          typeof (item as SavedShiftDefinition).startTime === "string" &&
          typeof (item as SavedShiftDefinition).endTime === "string"
      )
      .map((item) => ({
        ...item,
        weekdays: Array.isArray(item.weekdays)
          ? item.weekdays
          : [0, 1, 2, 3, 4, 5, 6],
        allowedGateIds: Array.isArray(item.allowedGateIds)
          ? item.allowedGateIds
          : [...STATION_GATES],
        isBuiltInPreset: false,
      }));
  } catch {
    return [];
  }
}

export function saveCustomShiftsList(shifts: SavedShiftDefinition[]): void {
  try {
    const customOnly = shifts.filter((s) => !s.isBuiltInPreset);
    window.localStorage.setItem(
      CUSTOM_SHIFTS_STORAGE_KEY,
      JSON.stringify(customOnly)
    );
  } catch {
    // Ignore storage constraints
  }
}

export function upsertCustomShift(shift: SavedShiftDefinition): SavedShiftDefinition[] {
  const existing = readCustomShifts();
  const nextCustom = [
    ...existing.filter((item) => item.code !== shift.code),
    { ...shift, isBuiltInPreset: false, createdAt: new Date().toISOString() },
  ];
  saveCustomShiftsList(nextCustom);
  return nextCustom;
}

export function removeCustomShift(code: string): SavedShiftDefinition[] {
  const nextCustom = readCustomShifts().filter((item) => item.code !== code);
  saveCustomShiftsList(nextCustom);
  return nextCustom;
}

export function getAllAvailableLocalShifts(): SavedShiftDefinition[] {
  const custom = readCustomShifts();
  const seenCodes = new Set(custom.map((c) => c.code));
  const merged = [
    ...custom,
    ...BUILT_IN_SHIFT_PRESETS.filter((p) => !seenCodes.has(p.code)),
  ];
  return merged;
}

export function formatWeekdaysSummary(days: number[]): string {
  const sorted = [...new Set(days)].sort((a, b) => a - b);
  if (sorted.length === 7) return "Daily (Mon–Sun)";
  if (
    sorted.length === 6 &&
    [0, 1, 2, 3, 4, 5].every((d, idx) => sorted[idx] === d)
  ) {
    return "Mon–Sat";
  }
  if (
    sorted.length === 5 &&
    [0, 1, 2, 3, 4].every((d, idx) => sorted[idx] === d)
  ) {
    return "Mon–Fri";
  }
  return sorted.map((d) => WEEKDAY_LABELS[d] ?? String(d)).join(", ") || "Custom";
}

export function buildGateShiftOptions(
  gateId: string,
  serverWindows: GateAccessWindowResponse[],
  localShifts: SavedShiftDefinition[]
): Array<{ label: string; value: string }> {
  const options: Array<{ label: string; value: string }> = [
    { label: "24×7 Unbounded Shift", value: "" },
  ];

  const syncedCodesForGate = new Set<string>();
  for (const w of serverWindows) {
    if (!w.is_active) continue;
    const permitsGate =
      w.allowed_gate_ids.length === 0 || w.allowed_gate_ids.includes(gateId);
    if (!permitsGate) continue;
    syncedCodesForGate.add(w.window_code);
    options.push({
      label: `${w.display_name} (${w.start_time_ist.slice(0, 5)}–${w.end_time_ist.slice(
        0,
        5
      )} IST · Synced)`,
      value: w.window_code,
    });
  }

  for (const s of localShifts) {
    if (syncedCodesForGate.has(s.code)) continue;
    const permitsGate =
      s.allowedGateIds.length === 0 || s.allowedGateIds.includes(gateId);
    if (!permitsGate) continue;
    options.push({
      label: `${s.displayName} (${s.startTime.slice(0, 5)}–${s.endTime.slice(
        0,
        5
      )} IST · ${s.isBuiltInPreset ? "Preset" : "Saved"})`,
      value: `${LOCAL_PREFIX}${s.code}`,
    });
  }

  return options;
}

export function extractLocalShiftSchedulesFromMetadata(
  customMetadata: Record<string, unknown> | undefined
): Record<string, LocalShiftScheduleEntry> {
  if (!customMetadata) return {};
  const raw = customMetadata.local_shift_schedules;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) return {};
  const out: Record<string, LocalShiftScheduleEntry> = {};
  for (const [gateId, entry] of Object.entries(raw as Record<string, unknown>)) {
    if (entry && typeof entry === "object") {
      const rec = entry as Record<string, unknown>;
      if (typeof rec.code === "string" && typeof rec.displayName === "string") {
        out[gateId] = {
          code: rec.code,
          displayName: rec.displayName,
          startTime: String(rec.startTime ?? ""),
          endTime: String(rec.endTime ?? ""),
        };
      }
    }
  }
  return out;
}

export function hydratePermSelectionsFromIdentity(
  gatePermissions: GatePermissionView[],
  customMetadata: Record<string, unknown> | undefined
): Record<string, GatePermissionInput> {
  const localMap = extractLocalShiftSchedulesFromMetadata(customMetadata);
  const map: Record<string, GatePermissionInput> = {};
  for (const gateId of STATION_GATES) {
    map[gateId] = { gate_id: gateId, window_code: null, is_allowed: false };
  }
  for (const perm of gatePermissions) {
    const localSched = localMap[perm.gate_id];
    map[perm.gate_id] = {
      gate_id: perm.gate_id,
      window_code:
        perm.window_code ??
        (localSched ? `${LOCAL_PREFIX}${localSched.code}` : null),
      is_allowed: perm.is_allowed,
    };
  }
  return map;
}

export function resolvePermissionsAndLocalSchedules(
  perms: GatePermissionInput[],
  serverWindows: GateAccessWindowResponse[],
  localShifts: SavedShiftDefinition[]
): {
  backendPermissions: GatePermissionInput[];
  localSchedules: Record<string, LocalShiftScheduleEntry>;
} {
  const serverByCode = new Map(serverWindows.map((w) => [w.window_code, w]));
  const localByCode = new Map(localShifts.map((s) => [s.code, s]));

  const localSchedules: Record<string, LocalShiftScheduleEntry> = {};
  const backendPermissions: GatePermissionInput[] = perms.map((p) => {
    const wc = p.window_code;
    if (!wc) {
      return { ...p, window_code: null };
    }
    if (wc.startsWith(LOCAL_PREFIX)) {
      const cleanCode = wc.slice(LOCAL_PREFIX.length);
      const syncedWin = serverByCode.get(cleanCode);
      if (
        syncedWin &&
        syncedWin.is_active &&
        (!p.is_allowed || syncedWin.allowed_gate_ids.includes(p.gate_id))
      ) {
        return { ...p, window_code: syncedWin.window_code };
      }
      const localShift = localByCode.get(cleanCode);
      if (localShift && p.is_allowed) {
        localSchedules[p.gate_id] = {
          code: localShift.code,
          displayName: localShift.displayName,
          startTime: localShift.startTime,
          endTime: localShift.endTime,
        };
      }
      return { ...p, window_code: null };
    }
    return p;
  });

  return { backendPermissions, localSchedules };
}
