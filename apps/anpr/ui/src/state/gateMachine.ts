import { LookupResult, Verdict, isValidIndianPlateFormat } from "../api/registrySchema";

export type GatePhase = "IDLE" | "DETECTED" | "CHECKING" | "HOLD";

export interface DetectionInput {
  plate: string;
  displayPlate?: string;
  confidence: number;
  plateType?: string;
  cameraId: string;
  tsUtc: string;
  cropUrl?: string;
  snapshotUrl?: string;
  lowConfidenceThreshold?: number;
}

export interface GateCardState {
  phase: GatePhase;
  requestId: number;
  detection: DetectionInput | null;
  lookup: LookupResult | null;
  queue: DetectionInput[];
  lastSeenByPlate: Record<string, number>;
  sseConnected: boolean;
}

export const INITIAL_GATE_STATE: GateCardState = {
  phase: "IDLE",
  requestId: 0,
  detection: null,
  lookup: null,
  queue: [],
  lastSeenByPlate: {},
  sseConnected: true,
};

export type GateAction =
  | { type: "NEW_DETECTION"; detection: DetectionInput; nowMs: number; cooldownMs?: number }
  | { type: "LOOKUP_COMPLETE"; requestId: number; result: LookupResult }
  | { type: "DISMISS_HOLD" }
  | { type: "CONFIRM_REVIEW"; actor: string }
  | { type: "SSE_STATUS"; connected: boolean };

export function requiresManualReview(det: DetectionInput): string | null {
  const thresh = det.lowConfidenceThreshold ?? 0.75;
  if (det.confidence < thresh) {
    return `Low OCR confidence (${Math.round(det.confidence * 100)}%) — verify plate before entry.`;
  }
  if (det.plateType !== "DEFENCE" && !isValidIndianPlateFormat(det.plate)) {
    return `Unrecognized plate format (${det.plate}) — verify plate text.`;
  }
  return null;
}

export function gateReducer(state: GateCardState, action: GateAction): GateCardState {
  switch (action.type) {
    case "SSE_STATUS":
      return { ...state, sseConnected: action.connected };

    case "NEW_DETECTION": {
      const cleanPlate = action.detection.plate.trim().toUpperCase();
      const cooldownMs = action.cooldownMs ?? 5000;
      const lastMs = state.lastSeenByPlate[cleanPlate];
      if (lastMs !== undefined && action.nowMs - lastMs < cooldownMs) {
        return state;
      }
      const nextSeen = { ...state.lastSeenByPlate, [cleanPlate]: action.nowMs };

      if (state.phase === "CHECKING" || state.phase === "HOLD") {
        const nextQueue = [action.detection, ...state.queue].slice(0, 4);
        return { ...state, queue: nextQueue, lastSeenByPlate: nextSeen };
      }

      const reviewReason = requiresManualReview(action.detection);
      if (reviewReason) {
        const reqId = state.requestId + 1;
        return {
          ...state,
          phase: "HOLD",
          requestId: reqId,
          detection: action.detection,
          lookup: {
            plate: cleanPlate,
            verdict: "REVIEW",
            reasons: [{ code: "NEEDS_REVIEW", text: reviewReason }],
            documents: [],
            checkedAt: new Date(action.nowMs).toISOString(),
            source: "local",
          },
          lastSeenByPlate: nextSeen,
        };
      }

      return {
        ...state,
        phase: "CHECKING",
        requestId: state.requestId + 1,
        detection: action.detection,
        lookup: null,
        lastSeenByPlate: nextSeen,
      };
    }

    case "LOOKUP_COMPLETE": {
      if (action.requestId !== state.requestId) {
        return state;
      }
      return {
        ...state,
        phase: "HOLD",
        lookup: action.result,
      };
    }

    case "CONFIRM_REVIEW": {
      if (!state.lookup || state.lookup.verdict !== "REVIEW") return state;
      const updated: LookupResult = {
        ...state.lookup,
        verdict: "ALLOWED",
        reasons: [{ code: "MANUAL_CONFIRM", text: `Confirmed for entry by ${action.actor}` }],
      };
      return { ...state, lookup: updated };
    }

    case "DISMISS_HOLD": {
      if (state.queue.length > 0) {
        const [nextDet, ...rest] = state.queue;
        return {
          ...state,
          phase: "CHECKING",
          requestId: state.requestId + 1,
          detection: nextDet,
          lookup: null,
          queue: rest,
        };
      }
      return {
        ...state,
        phase: "IDLE",
        detection: null,
        lookup: null,
      };
    }
  }
}

export function verdictIconLabel(v: Verdict): string {
  switch (v) {
    case "ALLOWED":
      return "ALLOWED";
    case "DENIED":
      return "DENIED";
    case "REVIEW":
      return "NEEDS REVIEW";
    case "UNKNOWN":
      return "UNKNOWN";
    case "ERROR":
      return "ERROR";
  }
}
