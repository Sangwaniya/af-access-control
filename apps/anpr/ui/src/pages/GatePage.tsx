import React, { useEffect, useRef, useState } from "react";
import { motion } from "framer-motion";
import { ShieldAlert } from "lucide-react";
import { RegistryClient } from "../api/registryClient";
import { LookupResult, Verdict } from "../api/registrySchema";
import { VehicleRecord } from "../components/VehicleRecord";
import { GateDirection, GateId, STATION_GATES, barrierActionForVerdict } from "../config/stationGates";
import { DetectionInput, requiresManualReview } from "../state/gateMachine";
import { useUiStore } from "../state/uiStore";

const client = new RegistryClient();
const MAX_SIMULTANEOUS = 3;

interface VehicleSlot {
  id: number;
  detection: DetectionInput;
  lookup: LookupResult | null;
  loading: boolean;
}

export function GatePage(): React.ReactElement {
  const {
    gateId,
    gateName,
    gateDirection,
    blockYellowVehicles,
    registryUrl,
    apiToken,
    detailLevel,
    expiringSoonDays,
    motionLevel,
    setSettings,
    recordLookup,
    addAudit,
  } = useUiStore();
  const isStrictGate = gateId === "G5_TECH" || blockYellowVehicles;
  const activeGateMeta = STATION_GATES.find((g) => g.id === gateId);
  const [slots, setSlots] = useState<VehicleSlot[]>([]);
  const [sseConnected, setSseConnected] = useState(true);
  const [clock, setClock] = useState("--:--:-- IST");
  const [fixingSlotId, setFixingSlotId] = useState<number | null>(null);
  const [fixInput, setFixInput] = useState("");
  const [streamOrigin, setStreamOrigin] = useState("");
  const [originReady, setOriginReady] = useState(false);
  const nextIdRef = useRef(1);
  const lastSeenRef = useRef<Record<string, number>>({});
  const abortMapRef = useRef<Map<number, AbortController>>(new Map());

  useEffect(() => {
    fetch("/api/control/state")
      .then((r) => (r.ok ? r.json() : null))
      .then((st: { display_url?: string } | null) => {
        if (st?.display_url) {
          setStreamOrigin(new URL(st.display_url).origin);
        }
      })
      .catch(() => {})
      .finally(() => setOriginReady(true));
  }, []);

  useEffect(() => {
    const id = setInterval(() => {
      setClock(new Date().toLocaleTimeString([], { hour12: false }) + " IST");
    }, 1000);
    return () => clearInterval(id);
  }, []);

  const runLookupForSlot = async (slotId: number, plate: string): Promise<void> => {
    abortMapRef.current.get(slotId)?.abort();
    const ac = new AbortController();
    abortMapRef.current.set(slotId, ac);
    try {
      const targetUrl = registryUrl.startsWith("/api/v1/vehicle-lookup")
        ? `/api/v1/vehicle-lookup?plate=${encodeURIComponent(plate)}`
        : `${registryUrl.replace(/\/$/, "")}/${encodeURIComponent(plate)}`;
      let res: LookupResult;
      if (registryUrl.startsWith("/api/v1/vehicle-lookup")) {
        const raw = await fetch(targetUrl, { signal: ac.signal });
        if (!raw.ok) {
          res = {
            plate,
            verdict: "ERROR",
            reasons: [{ code: `HTTP_${raw.status}`, text: `Lookup failed (${raw.status})` }],
            documents: [],
            checkedAt: new Date().toISOString(),
            source: "api",
          };
        } else {
          const data = (await raw.json()) as Record<string, unknown>;
          if (data.api_unavailable) {
            res = {
              plate,
              verdict: "ERROR",
              reasons: [{ code: "API_DOWN", text: "Registry API unreachable. Verify pass manually." }],
              documents: [],
              checkedAt: new Date().toISOString(),
              source: "api",
            };
          } else if (!data.found) {
            res = {
              plate,
              verdict: "UNKNOWN",
              reasons: [{ code: "NOT_FOUND", text: "Vehicle not found in station registry" }],
              documents: [],
              checkedAt: new Date().toISOString(),
              source: "api",
            };
          } else {
            const tier = String(data.alert_tier || "GREEN").toUpperCase();
            const halted = Boolean(data.is_blacklisted || data.sentry_halt_required);
            const isYellow = tier === "AMBER" || tier === "YELLOW";
            const verdict: Verdict =
              halted || tier === "RED" || (isYellow && isStrictGate)
                ? "DENIED"
                : isYellow
                  ? "REVIEW"
                  : "ALLOWED";
            const certs = Array.isArray(data.certificates) ? (data.certificates as Array<Record<string, unknown>>) : [];
            const defaultReason =
              isYellow && isStrictGate
                ? `Strict gate (${gateId}): Yellow warning held at barrier`
                : data.primary_reason === "COMPLIANT"
                  ? "All documents are valid"
                  : data.primary_reason;
            res = {
              plate,
              verdict,
              reasons: [{
                code: String(data.primary_reason || verdict),
                text: String(data.blacklist_reason || defaultReason || "All documents are valid"),
              }],
              owner: data.owner ? { name: String(data.owner), rankOrDesignation: "", id: String(data.service_no || ""), unit: String(data.owner_pass_code || "") } : undefined,
              vehicle: data.vehicle_desc ? { make: String(data.vehicle_desc), model: "", colour: "", type: String(data.vehicle_category || "") } : undefined,
              pass: data.station_permit_no ? { id: String(data.station_permit_no), validFrom: "", validTo: String(data.permit_valid_until || "") } : undefined,
              presence: data.presence_state === "INSIDE" || data.presence_state === "OUTSIDE" ? data.presence_state : undefined,
              documents: certs.map((c) => ({
                kind: (String(c.doc_kind || "RC").replace("DL", "LICENCE").replace("STATION_PERMIT", "PERMIT") as "RC" | "LICENCE" | "INSURANCE" | "PUC" | "PERMIT"),
                validTo: String(c.expiry_date || ""),
                daysRemaining: typeof c.days_remaining === "number" ? c.days_remaining : undefined,
                status: String(c.tier || "").toUpperCase() === "RED"
                  ? "EXPIRED"
                  : (String(c.tier || "").toUpperCase() === "AMBER" || String(c.tier || "").toUpperCase() === "YELLOW")
                    ? "EXPIRING"
                    : "VALID",
              })),
              checkedAt: new Date().toISOString(),
              source: "api",
            };
          }
        }
      } else {
        res = await client.lookupPlate(plate, { baseUrl: registryUrl, token: apiToken }, ac.signal);
      }
      const enriched: LookupResult = { ...res, gateId, gateName, gateDirection };
      setSlots((prev) => prev.map((s) => (s.id === slotId ? { ...s, lookup: enriched, loading: false } : s)));
      recordLookup(enriched);
    } catch {
      if (!ac.signal.aborted) {
        const errRes: LookupResult = {
          plate,
          verdict: "ERROR",
          reasons: [{ code: "NETWORK_ERR", text: "Registry API unreachable. Never allowing by default." }],
          documents: [],
          checkedAt: new Date().toISOString(),
          source: "api",
        };
        setSlots((prev) => prev.map((s) => (s.id === slotId ? { ...s, lookup: errRes, loading: false } : s)));
      }
    } finally {
      abortMapRef.current.delete(slotId);
    }
  };

  const pushDetection = (detection: DetectionInput, cooldownMs = 5000, skipManualReview = false): void => {
    const cleanPlate = detection.plate.trim().toUpperCase();
    if (!cleanPlate) return;
    const nowMs = Date.now();
    const lastMs = lastSeenRef.current[cleanPlate];
    if (lastMs !== undefined && nowMs - lastMs < cooldownMs) {
      return;
    }
    lastSeenRef.current[cleanPlate] = nowMs;

    const slotId = nextIdRef.current++;
    const reviewReason = skipManualReview ? null : requiresManualReview(detection);
    if (reviewReason) {
      const reviewLookup: LookupResult = {
        plate: cleanPlate,
        verdict: "REVIEW",
        reasons: [{ code: "NEEDS_REVIEW", text: reviewReason }],
        documents: [],
        checkedAt: new Date(nowMs).toISOString(),
        source: "local",
      };
      setSlots((prev) => [
        { id: slotId, detection, lookup: reviewLookup, loading: false },
        ...prev.filter((s) => s.detection.plate.trim().toUpperCase() !== cleanPlate),
      ].slice(0, MAX_SIMULTANEOUS));
      return;
    }

    setSlots((prev) => [
      { id: slotId, detection, lookup: null, loading: true },
      ...prev.filter((s) => s.detection.plate.trim().toUpperCase() !== cleanPlate),
    ].slice(0, MAX_SIMULTANEOUS));
    void runLookupForSlot(slotId, cleanPlate);
  };

  useEffect(() => {
    if (!originReady || typeof EventSource === "undefined") return;
    const es = new EventSource(`${streamOrigin}/api/v1/events/stream?live=1`);
    es.addEventListener("vehicle", (ev) => {
      try {
        const d = JSON.parse((ev as MessageEvent<string>).data) as Record<string, unknown>;
        const plate = String(d.plate || "").trim();
        if (!plate) return;
        pushDetection({
          plate,
          displayPlate: String(d.display_plate || plate),
          confidence: Number(d.confidence || 0.95),
          plateType: String(d.plate_type || "STANDARD"),
          cameraId: String(d.camera_id || "cam-01"),
          tsUtc: String(d.ts_utc || new Date().toISOString()),
          cropUrl: typeof d.crop_url === "string" ? d.crop_url : undefined,
        });
        setSseConnected(true);
      } catch {
        /* ignore malformed frame */
      }
    });
    es.onerror = () => setSseConnected(false);
    return () => es.close();
  }, [streamOrigin, originReady]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      const top = slots[0];
      if (!top) return;
      if (e.key === "e" || e.key === "E") {
        setFixInput(top.detection.plate);
        setFixingSlotId(top.id);
      } else if (e.key === "Enter" && top.lookup?.verdict === "REVIEW") {
        setSlots((prev) =>
          prev.map((s) =>
            s.id === top.id && s.lookup
              ? {
                  ...s,
                  lookup: {
                    ...s.lookup,
                    verdict: "ALLOWED",
                    reasons: [{ code: "MANUAL_CONFIRM", text: "Confirmed for entry by operator" }],
                  },
                }
              : s,
          ),
        );
        addAudit("CONFIRM_REVIEW", top.lookup.plate);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [slots, addAudit]);

  const startLiveCamera = async (): Promise<void> => {
    try {
      await fetch("/api/control/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode: "camera", source: "0" }),
      });
    } catch {
      /* ignore if running standalone display_server */
    }
  };

  const stopLiveCamera = async (): Promise<void> => {
    try {
      await fetch("/api/control/stop", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    } catch {
      /* ignore */
    }
  };

  const simulatePlate = (plate: string, skipManualReview = false): void => {
    pushDetection(
      {
        plate,
        confidence: 0.98,
        plateType: "STANDARD",
        cameraId: "cam-01",
        tsUtc: new Date().toISOString(),
      },
      0,
      skipManualReview,
    );
  };

  const reduceAnim = motionLevel === "off";

  return (
    <div className="grid-gate" aria-live="polite">
      <section className="card">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div>
            <div className="row" style={{ gap: 8 }}>
              <h2>Watching {gateName}</h2>
              {isStrictGate && (
                <span
                  style={{
                    fontSize: 11,
                    fontWeight: 700,
                    padding: "2px 8px",
                    borderRadius: 4,
                    background: "#FEE2E2",
                    color: "#B91C1C",
                    border: "1px solid #FCA5A5",
                  }}
                >
                  STRICT GATE
                </span>
              )}
            </div>
            <div className="mono muted">
              {clock} &bull; {activeGateMeta?.cameraId ?? "CAM-G2-01"} &bull; {gateDirection} &bull; {sseConnected ? "Live stream connected" : "Stream reconnecting..."}
            </div>
          </div>
          <div className="row" style={{ gap: 6 }}>
            <select
              aria-label="Active station gate"
              value={gateId}
              style={{ minHeight: 34, padding: "4px 8px", fontSize: 13 }}
              onChange={(e) => {
                const id = e.target.value as GateId;
                const meta = STATION_GATES.find((g) => g.id === id);
                const name = meta?.name ?? id;
                setSettings({
                  gateId: id,
                  gateName: name,
                  blockYellowVehicles: Boolean(meta?.strictDefault),
                });
                void fetch("/api/control/gate", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ gate_id: id, gate_name: name, direction: gateDirection }),
                }).catch(() => {});
              }}
            >
              {STATION_GATES.map((g) => (
                <option key={g.id} value={g.id}>{g.name}</option>
              ))}
            </select>
            <select
              aria-label="Gate direction"
              value={gateDirection}
              style={{ minHeight: 34, padding: "4px 8px", fontSize: 13 }}
              onChange={(e) => {
                const dir = e.target.value as GateDirection;
                setSettings({ gateDirection: dir });
                void fetch("/api/control/gate", {
                  method: "POST",
                  headers: { "Content-Type": "application/json" },
                  body: JSON.stringify({ gate_id: gateId, gate_name: gateName, direction: dir }),
                }).catch(() => {});
              }}
            >
              <option value="ENTRY">Entry</option>
              <option value="EXIT">Exit</option>
            </select>
          </div>
          <div className="row">
            <button type="button" className="btn" onClick={() => void startLiveCamera()}>
              Start camera
            </button>
            <button type="button" className="btn btn-danger" onClick={() => void stopLiveCamera()}>
              Stop
            </button>
            <button type="button" className="btn btn-sec" onClick={() => simulatePlate("TN37DQ4318")}>
              Simulate a vehicle
            </button>
          </div>
        </div>
        <img
          src={`${streamOrigin}/api/v1/video/stream`}
          alt="24/7 Live Gate Camera Feed"
          style={{ width: "100%", aspectRatio: "16/9", background: "#000", borderRadius: 8, objectFit: "contain" }}
        />
      </section>

      <section className="card">
        {!sseConnected && (
          <div className="stream-notice" role="status">
            <ShieldAlert size={16} aria-hidden="true" />
            <span>Live camera stream standby — press <b>Simulate a vehicle</b> or start capture.</span>
          </div>
        )}

        {slots.length === 0 ? (
          <div style={{ padding: "40px 16px", textAlign: "center", display: "flex", flexDirection: "column", gap: 12 }}>
            <div className="mono" style={{ fontSize: "2.4rem", fontWeight: 700 }}>{clock}</div>
            <div className="muted">Watching {gateName} &bull; Ready for next vehicle</div>
          </div>
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 12 }}>
            {slots.length > 1 && (
              <div className="row" style={{ justifyContent: "space-between", paddingBottom: 4, borderBottom: "1px solid var(--border)" }}>
                <span className="muted" style={{ fontWeight: 700, color: "var(--accent)" }}>
                  {slots.length} vehicles at gate
                </span>
                <button
                  type="button"
                  className="btn btn-sec"
                  style={{ minHeight: 32, padding: "4px 10px", fontSize: 13 }}
                  onClick={() => setSlots([])}
                >
                  Clear all
                </button>
              </div>
            )}

            {slots.map((slot) => (
              <motion.div
                key={slot.id}
                initial={reduceAnim ? false : { opacity: 0, rotateX: -6, y: 6 }}
                animate={{ opacity: 1, rotateX: 0, y: 0 }}
                transition={{ duration: reduceAnim ? 0 : 0.24 }}
                style={{
                  display: "flex",
                  flexDirection: "column",
                  gap: 8,
                  paddingBottom: slots.length > 1 ? 10 : 0,
                  borderBottom: slots.length > 1 ? "1px solid var(--border)" : "none",
                }}
              >
                {slot.loading || !slot.lookup ? (
                  <div className="row" style={{ justifyContent: "space-between" }}>
                    <div className="verdict-banner v-UNKNOWN" style={{ flex: 1 }}>Checking station registry...</div>
                    <div className="plate-tile">
                      <span className="ind-strip" aria-hidden="true">IND</span>
                      <span>{slot.detection.displayPlate || slot.detection.plate}</span>
                    </div>
                  </div>
                ) : (
                  <>
                    <VehicleRecord
                      record={slot.lookup}
                      detailLevel={slots.length > 1 && detailLevel === "full" ? "standard" : detailLevel}
                      expiringSoonDays={expiringSoonDays}
                      compact
                      barrierAction={barrierActionForVerdict(slot.lookup.verdict, isStrictGate, gateDirection)}
                      gateLabel={`${gateName} • ${gateDirection === "EXIT" ? "Exit" : "Entry"}`}
                    />

                    <div className="row">
                      {slot.lookup.verdict === "REVIEW" && (
                        <button
                          type="button"
                          className="btn"
                          style={{ minHeight: 36, padding: "4px 12px", fontSize: 14 }}
                          onClick={() => {
                            const p = slot.lookup?.plate ?? "";
                            setSlots((prev) =>
                              prev.map((s) =>
                                s.id === slot.id && s.lookup
                                  ? {
                                      ...s,
                                      lookup: {
                                        ...s.lookup,
                                        verdict: "ALLOWED",
                                        reasons: [{ code: "MANUAL_CONFIRM", text: "Confirmed for entry by operator" }],
                                      },
                                    }
                                  : s,
                              ),
                            );
                            addAudit("CONFIRM_REVIEW", p);
                          }}
                        >
                          Let in
                        </button>
                      )}
                      <button
                        type="button"
                        className="btn btn-sec"
                        style={{ minHeight: 36, padding: "4px 12px", fontSize: 14 }}
                        onClick={() => {
                          setFixInput(slot.detection.plate);
                          setFixingSlotId(slot.id);
                        }}
                      >
                        Fix plate
                      </button>
                      <button
                        type="button"
                        className="btn btn-sec"
                        style={{ minHeight: 36, padding: "4px 12px", fontSize: 14 }}
                        onClick={() => {
                          addAudit("WRONG_READ", slot.detection.plate);
                          setSlots((prev) => prev.filter((s) => s.id !== slot.id));
                        }}
                      >
                        Wrong read
                      </button>
                      <button
                        type="button"
                        className="btn btn-sec"
                        style={{ minHeight: 36, padding: "4px 12px", fontSize: 14 }}
                        onClick={() => setSlots((prev) => prev.filter((s) => s.id !== slot.id))}
                      >
                        Dismiss
                      </button>
                    </div>

                    {fixingSlotId === slot.id && (
                      <div className="row">
                        <input
                          aria-label="Corrected plate number"
                          value={fixInput}
                          onChange={(e) => setFixInput(e.target.value.toUpperCase())}
                        />
                        <button
                          type="button"
                          className="btn"
                          onClick={() => {
                            const clean = fixInput.trim().toUpperCase();
                            if (!clean) return;
                            setFixingSlotId(null);
                            addAudit("FIX_PLATE", `${slot.detection.plate} -> ${clean}`);
                            setSlots((prev) => prev.filter((s) => s.id !== slot.id));
                            simulatePlate(clean, true);
                          }}
                        >
                          Recheck plate
                        </button>
                      </div>
                    )}
                  </>
                )}
              </motion.div>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}
