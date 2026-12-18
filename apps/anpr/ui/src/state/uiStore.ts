import { create } from "zustand";
import { LookupResult } from "../api/registrySchema";
import { GateDirection, GateId } from "../config/stationGates";

export type UserRole = "operator" | "supervisor" | "admin";
export type DetailLevel = "minimal" | "standard" | "full";
export type ThemeMode = "light" | "dark" | "auto";

export interface AuditEntry {
  ts: string;
  user: string;
  action: string;
  detail: string;
}

export type MotionLevel = "cinematic" | "balanced" | "minimal" | "off";

interface UiState {
  role: UserRole;
  userName: string;
  stationName: string;
  gateId: GateId;
  gateName: string;
  gateDirection: GateDirection;
  blockYellowVehicles: boolean;
  duplicateCooldownSec: number;
  registryUrl: string;
  apiToken: string; // Kept in memory only, never localStorage
  detailLevel: DetailLevel;
  motionLevel: MotionLevel;
  soundOnDenied: boolean;
  language: "en" | "hi";
  theme: ThemeMode;
  expiringSoonDays: number;
  wizardDone: boolean;
  locked: boolean;
  history: LookupResult[];
  auditLog: AuditEntry[];
  setRole: (role: UserRole) => void;
  setSettings: (patch: Partial<UiState>) => void;
  recordLookup: (res: LookupResult) => void;
  addAudit: (action: string, detail: string) => void;
  setLocked: (locked: boolean) => void;
}

export const useUiStore = create<UiState>((set) => ({
  role: "admin",
  userName: "admin",
  stationName: "Air Force Station Sulur",
  gateId: "G2_MAIN",
  gateName: "Gate 2 (Main Gate)",
  gateDirection: "ENTRY",
  blockYellowVehicles: false,
  duplicateCooldownSec: 60,
  registryUrl: "/api/v1/vehicle-lookup",
  apiToken: "",
  detailLevel: "full",
  motionLevel: "cinematic",
  soundOnDenied: false,
  language: "en",
  theme: "light",
  expiringSoonDays: 60,
  wizardDone: true,
  locked: false,
  history: [],
  auditLog: [],
  setRole: (role) => set({ role }),
  setSettings: (patch) => set((s) => ({ ...s, ...patch })),
  recordLookup: (res) =>
    set((s) => {
      const prevPlate = s.history.find((h) => h.plate === res.plate);
      const isExit = res.gateDirection === "EXIT";
      const enriched: LookupResult = {
        ...res,
        entryTime: isExit ? (res.entryTime ?? prevPlate?.entryTime) : (res.entryTime ?? res.checkedAt),
        exitTime: isExit ? (res.exitTime ?? res.checkedAt) : res.exitTime,
      };
      return {
        history: [enriched, ...s.history].slice(0, 500),
      };
    }),
  addAudit: (action, detail) =>
    set((s) => ({
      auditLog: [{ ts: new Date().toISOString(), user: s.userName, action, detail }, ...s.auditLog].slice(0, 200),
    })),
  setLocked: (locked) => set({ locked }),
}));
