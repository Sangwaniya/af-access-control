import { Verdict } from "../api/registrySchema";

export type GateId =
  | "G1_TRICHY"
  | "G2_MAIN"
  | "G3_KADAMPADI"
  | "G4_KV_SCHOOL"
  | "G5_TECH"
  | "G6_WELFARE"
  | "G7_TARANG";

export interface StationGateMeta {
  id: GateId;
  name: string;
  cameraId: string;
  note: string;
  strictDefault?: boolean;
}

export const STATION_GATES: StationGateMeta[] = [
  { id: "G1_TRICHY", name: "Gate 1 (Trichy Road)", cameraId: "CAM-G1-01", note: "Trichy Road entry" },
  { id: "G2_MAIN", name: "Gate 2 (Main Gate)", cameraId: "CAM-G2-01", note: "Primary ANPR + RFID + BA" },
  { id: "G3_KADAMPADI", name: "Gate 3 (Kadampadi)", cameraId: "CAM-G3-01", note: "Kadampadi gate" },
  { id: "G4_KV_SCHOOL", name: "Gate 4 (KV School Gate)", cameraId: "CAM-G4-01", note: "School gate" },
  { id: "G5_TECH", name: "Gate 5 (Technical Area Gate)", cameraId: "CAM-G5-01", note: "Strict enforcement", strictDefault: true },
  { id: "G6_WELFARE", name: "Gate 6 (Welfare / Domestic)", cameraId: "CAM-G6-01", note: "Domestic area" },
  { id: "G7_TARANG", name: "Gate 7 (Tarang Shakti / Exercise Surge)", cameraId: "CAM-G7-01", note: "Exercise surge gate" },
];

export type GateDirection = "ENTRY" | "EXIT";

export function barrierActionForVerdict(
  verdict: Verdict,
  strictGate: boolean,
  direction: GateDirection = "ENTRY",
): string {
  const dirWord = direction === "EXIT" ? "exit" : "entry";
  switch (verdict) {
    case "ALLOWED":
      return `Open boom barrier — Allow ${dirWord}`;
    case "REVIEW":
      return strictGate
        ? "Hold at barrier — Strict gate enforcement"
        : `Yellow warning — Allow ${dirWord} with caution`;
    case "DENIED":
      return "Keep barrier closed — Sentry halt required";
    case "UNKNOWN":
      return "Hold at barrier — Verify pass manually";
    case "ERROR":
      return "Hold at barrier — Registry unreachable";
  }
}
