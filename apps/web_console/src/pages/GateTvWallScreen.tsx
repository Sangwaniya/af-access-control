import { useEffect, useMemo, useRef, useState } from "react";
import {
  ApiError,
  apiRequest,
  buildGateWallWsUrl,
  formatIstTimestamp,
  getStoredKioskToken,
  getStoredOperatorToken,
  setStoredKioskToken,
} from "../api/client";
import type {
  CertificateComplianceItem,
  ComplianceAlertTier,
  GateCapabilityProfileResponse,
  GateLedVehicleBannerPayload,
  GatePostureLevel,
  GateWallLiveEvent,
  GateWallPersonnelBanner,
  GateWallStateSnapshotResponse,
  PresenceState,
  PunchDecision,
  VehicleDocKind,
  WatchdogAlertResponse,
} from "../api/types";

interface GateTvWallScreenProps {
  gateId: string;
  initialKioskToken?: string | null;
  onExitWall?: () => void;
}

const ALL_VEHICLE_DOCS: readonly VehicleDocKind[] = [
  "RC",
  "DL",
  "INSURANCE",
  "PUC",
  "STATION_PERMIT",
];

const DOC_DISPLAY_LABELS: Record<VehicleDocKind, string> = {
  RC: "RC",
  DL: "DL",
  INSURANCE: "INSURANCE",
  PUC: "PUC",
  STATION_PERMIT: "STATION PERMIT",
};

const BACKOFF_STEPS_MS = [1000, 2000, 5000] as const;

function resolveWallToken(gateId: string, initialToken?: string | null): string | null {
  if (initialToken && initialToken.trim()) {
    return initialToken.trim();
  }
  try {
    const params = new URLSearchParams(window.location.search);
    const qpKiosk = params.get("kiosk_token") || params.get("token");
    if (qpKiosk && qpKiosk.trim()) {
      setStoredKioskToken(gateId, qpKiosk.trim());
      return qpKiosk.trim();
    }
  } catch {
    // Ignore malformed query search
  }
  return getStoredKioskToken(gateId) || getStoredOperatorToken();
}

function movementBadgeText(
  decision: PunchDecision,
  resultingPresence: PresenceState | null
): string {
  if (decision === "DUPLICATE_IGNORED") {
    return "DUPLICATE IGNORED (<60s)";
  }
  if (decision === "ACCEPTED_IN" || resultingPresence === "INSIDE") {
    return "IN";
  }
  if (decision === "ACCEPTED_OUT" || resultingPresence === "OUTSIDE") {
    return "OUT";
  }
  return decision;
}

function tierDisplayHeadline(tier: ComplianceAlertTier): string {
  if (tier === "RED") {
    return "HALT — SENTRY CHECK REQUIRED";
  }
  if (tier === "YELLOW") {
    return "EXPIRY / DUPLICATE ADVISORY";
  }
  return "CLEAR TO PROCEED";
}

function formatPostureLabel(
  gateId: string,
  postureLevel: GatePostureLevel | null,
  vehicleBanner: GateLedVehicleBannerPayload | null
): { label: string; badgeClass: string } {
  if (postureLevel === "LEVEL_4_HIGH_ALERT") {
    return { label: "HIGH ALERT", badgeClass: "badge badge-red" };
  }
  if (postureLevel === "LEVEL_2_DEGRADED_HARDWARE") {
    return { label: "DEGRADED", badgeClass: "badge badge-yellow" };
  }
  if (postureLevel === "LEVEL_1_EMERGENCY_SCRAMBLE") {
    return { label: "TARANG SHAKTI SCRAMBLE", badgeClass: "badge badge-red" };
  }
  if (vehicleBanner?.primary_reason.startsWith("HIGH_ALERT_")) {
    return { label: "HIGH ALERT", badgeClass: "badge badge-red" };
  }
  if (vehicleBanner?.primary_reason.startsWith("DEGRADED_")) {
    return { label: "DEGRADED", badgeClass: "badge badge-yellow" };
  }
  if (gateId === "G7_TARANG") {
    return { label: "TARANG SHAKTI SCRAMBLE", badgeClass: "badge badge-sky" };
  }
  return { label: "STANDARD POSTURE", badgeClass: "badge badge-green" };
}

function tierCssClass(tier: ComplianceAlertTier): string {
  if (tier === "RED") {
    return "tier-red";
  }
  if (tier === "YELLOW") {
    return "tier-yellow";
  }
  return "tier-green";
}

function tierBadgeClass(tier: ComplianceAlertTier): string {
  if (tier === "RED") {
    return "badge badge-red";
  }
  if (tier === "YELLOW") {
    return "badge badge-yellow";
  }
  return "badge badge-green";
}

function formatDaysBadge(item: CertificateComplianceItem | undefined): string {
  if (!item) {
    return "NOT CHECKED";
  }
  if (item.is_exempt) {
    return "EXEMPT";
  }
  if (item.days_remaining === null) {
    return "MISSING";
  }
  if (item.days_remaining < 0) {
    return `EXPIRED (${Math.abs(item.days_remaining)}d ago)`;
  }
  return `${item.days_remaining}d remaining`;
}

export function GateTvWallScreen({
  gateId,
  initialKioskToken,
  onExitWall,
}: GateTvWallScreenProps) {
  const normalizedGate = gateId.trim().toUpperCase();
  const [token] = useState<string | null>(() =>
    resolveWallToken(normalizedGate, initialKioskToken)
  );
  const [vehicleBanner, setVehicleBanner] =
    useState<GateLedVehicleBannerPayload | null>(null);
  const [personnelBanner, setPersonnelBanner] =
    useState<GateWallPersonnelBanner | null>(null);
  const [latestAlert, setLatestAlert] = useState<WatchdogAlertResponse | null>(
    null
  );
  const [recentEvents, setRecentEvents] = useState<GateWallLiveEvent[]>([]);
  const [lastUpdated, setLastUpdated] = useState<string | null>(null);
  const [postureLevel, setPostureLevel] = useState<GatePostureLevel | null>(
    null
  );
  const [wsStatus, setWsStatus] = useState<"ONLINE" | "RECONNECTING">(
    "RECONNECTING"
  );
  const [snapshotError, setSnapshotError] = useState<string | null>(null);
  const [lastBannerKind, setLastBannerKind] = useState<"VEHICLE" | "PERSONNEL">(
    "VEHICLE"
  );

  const attemptRef = useRef(0);

  useEffect(() => {
    let active = true;
    setSnapshotError(null);

    void (async () => {
      try {
        const snap = await apiRequest<GateWallStateSnapshotResponse>(
          `/api/v1/command/gates/${encodeURIComponent(normalizedGate)}/wall-state`,
          { token }
        );
        if (!active) {
          return;
        }
        setVehicleBanner(snap.latest_vehicle_banner);
        setPersonnelBanner(snap.latest_personnel_banner);
        setRecentEvents(snap.recent_events.slice(-8).reverse());
        setLastUpdated(snap.updated_at);
        if (snap.latest_vehicle_banner && !snap.latest_personnel_banner) {
          setLastBannerKind("VEHICLE");
        } else if (snap.latest_personnel_banner && !snap.latest_vehicle_banner) {
          setLastBannerKind("PERSONNEL");
        }
      } catch (err) {
        if (!active) {
          return;
        }
        setSnapshotError(
          err instanceof ApiError
            ? err.detail
            : "Unable to load initial gate wall snapshot"
        );
      }

      if (token && !token.startsWith("afsk1.")) {
        try {
          const cap = await apiRequest<GateCapabilityProfileResponse>(
            `/api/v1/policies/gates/${encodeURIComponent(normalizedGate)}/capabilities`,
            { token }
          );
          if (active) {
            setPostureLevel(cap.posture_level);
          }
        } catch {
          // Non-operator / restricted contexts skip policy capability fetch silently
        }
      }
    })();

    return () => {
      active = false;
    };
  }, [normalizedGate, token]);

  useEffect(() => {
    let disposed = false;
    let socket: WebSocket | null = null;
    let reconnectTimer: number | null = null;

    function connect() {
      if (disposed) {
        return;
      }
      const wsUrl = buildGateWallWsUrl(normalizedGate, token);
      try {
        socket = new WebSocket(wsUrl);
      } catch {
        setWsStatus("RECONNECTING");
        scheduleReconnect();
        return;
      }

      socket.onopen = () => {
        if (disposed) {
          return;
        }
        attemptRef.current = 0;
        setWsStatus("ONLINE");
      };

      socket.onmessage = (msg) => {
        if (disposed) {
          return;
        }
        try {
          const evt = JSON.parse(String(msg.data)) as GateWallLiveEvent;
          setLastUpdated(evt.emitted_at);
          if (evt.vehicle_banner) {
            setVehicleBanner(evt.vehicle_banner);
            setLastBannerKind("VEHICLE");
          }
          if (evt.personnel_banner) {
            setPersonnelBanner(evt.personnel_banner);
            setLastBannerKind("PERSONNEL");
          }
          if (evt.watchdog_alert) {
            setLatestAlert(evt.watchdog_alert);
          }
          if (evt.event_kind !== "HEARTBEAT_STATE") {
            setRecentEvents((prev) => [evt, ...prev].slice(0, 8));
          }
        } catch {
          // Ignore malformed WS frame
        }
      };

      socket.onerror = () => {
        if (!disposed) {
          setWsStatus("RECONNECTING");
        }
      };

      socket.onclose = () => {
        if (disposed) {
          return;
        }
        setWsStatus("RECONNECTING");
        scheduleReconnect();
      };
    }

    function scheduleReconnect() {
      if (disposed) {
        return;
      }
      const idx = Math.min(attemptRef.current, BACKOFF_STEPS_MS.length - 1);
      const delayMs = BACKOFF_STEPS_MS[idx] ?? 5000;
      attemptRef.current += 1;
      reconnectTimer = window.setTimeout(connect, delayMs);
    }

    connect();

    return () => {
      disposed = true;
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
      }
      if (socket && socket.readyState <= 1) {
        socket.close();
      }
    };
  }, [normalizedGate, token]);

  const activeTier: ComplianceAlertTier = useMemo(() => {
    if (lastBannerKind === "PERSONNEL" && personnelBanner) {
      return personnelBanner.alert_tier;
    }
    if (vehicleBanner) {
      return vehicleBanner.alert_tier;
    }
    if (personnelBanner) {
      return personnelBanner.alert_tier;
    }
    return "GREEN";
  }, [lastBannerKind, personnelBanner, vehicleBanner]);

  const activeHeadline = useMemo(() => {
    if (lastBannerKind === "PERSONNEL" && personnelBanner) {
      return personnelBanner.headline_text;
    }
    if (vehicleBanner) {
      return vehicleBanner.headline_banner;
    }
    if (personnelBanner) {
      return personnelBanner.headline_text;
    }
    return "GATE READY — AWAITING VEHICLE ANPR OR BIOMETRIC PUNCH";
  }, [lastBannerKind, personnelBanner, vehicleBanner]);

  const certByKind = useMemo(() => {
    const map = new Map<VehicleDocKind, CertificateComplianceItem>();
    if (vehicleBanner) {
      for (const item of vehicleBanner.certificate_badges) {
        map.set(item.doc_kind, item);
      }
    }
    return map;
  }, [vehicleBanner]);

  const posture = formatPostureLabel(normalizedGate, postureLevel, vehicleBanner);
  const anyBaCheckRequired =
    Boolean(personnelBanner?.ba_check_prompt_required) ||
    Boolean(vehicleBanner?.ba_check_prompt_required);

  return (
    <div className="tv-wall-shell" data-testid="gate-tv-wall">
      <header className="tv-topbar">
        <div className="row-actions">
          <span className="tv-gate-id">{normalizedGate}</span>
          <span className={posture.badgeClass}>{posture.label}</span>
          {token?.startsWith("afsk1.") && (
            <span className="badge badge-sky">WALL KIOSK SCOPED AUTH</span>
          )}
        </div>
        <div className="row-actions">
          <span
            className={
              wsStatus === "ONLINE" ? "badge badge-green" : "badge badge-yellow"
            }
          >
            {wsStatus === "ONLINE" ? "LINK ONLINE" : "RECONNECTING"}
          </span>
          <span className="badge badge-neutral mono">
            Updated: {formatIstTimestamp(lastUpdated)}
          </span>
          {onExitWall && (
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={onExitWall}
            >
              Operator Console
            </button>
          )}
        </div>
      </header>

      {snapshotError && (
        <div className="alert-banner alert-error">{snapshotError}</div>
      )}

      <section
        className={`tv-status-banner ${tierCssClass(activeTier)}`}
        aria-live="polite"
      >
        <div>
          <h1 className="tv-banner-headline">
            {activeTier} — {tierDisplayHeadline(activeTier)}
          </h1>
          <p className="tv-banner-sub">{activeHeadline}</p>
        </div>
        {lastBannerKind === "VEHICLE" && vehicleBanner?.sentry_halt_required && (
          <span className="badge badge-red" style={{ fontSize: "1rem", padding: "0.45rem 0.9rem" }}>
            SENTRY HALT MANDATORY
          </span>
        )}
      </section>

      {anyBaCheckRequired && (
        <div className="tv-ba-flash" role="alert">
          [BA CHECK REQUIRED] — SENTRY BREATHALYZER SCREENING MANDATORY
        </div>
      )}

      {latestAlert && (
        <div className="alert-banner alert-error">
          WATCHDOG ALERT ({latestAlert.alert_kind}): {latestAlert.subject_code}{" "}
          {latestAlert.subject_display_name} — {latestAlert.detail_message}
        </div>
      )}

      <main className="tv-main-grid">
        {/* Vehicle ANPR & 5-Certificate Compliance Matrix */}
        <section className="tv-panel" aria-label="Vehicle ANPR and Certificate Matrix">
          <div className="card-header" style={{ marginBottom: 0 }}>
            <h2 className="card-title">Vehicle ANPR &amp; 5-Certificate Matrix</h2>
            {vehicleBanner && (
              <span className={tierBadgeClass(vehicleBanner.alert_tier)}>
                {vehicleBanner.plate_format}
              </span>
            )}
          </div>

          {vehicleBanner ? (
            <>
              <div
                style={{
                  display: "flex",
                  flexWrap: "wrap",
                  alignItems: "center",
                  justifyContent: "space-between",
                  gap: "0.9rem",
                }}
              >
                <div className="tv-plate-display" data-testid="tv-plate-display">
                  {vehicleBanner.plate_display}
                </div>
                <div style={{ display: "flex", flexDirection: "column", gap: "0.45rem" }}>
                  <div className="row-actions">
                    {vehicleBanner.vehicle_pass_code && (
                      <span className="badge badge-sky mono">
                        {vehicleBanner.vehicle_pass_code}
                      </span>
                    )}
                    <span
                      className={
                        vehicleBanner.movement_decision === "DUPLICATE_IGNORED"
                          ? "badge badge-yellow"
                          : vehicleBanner.sentry_halt_required
                            ? "badge badge-red"
                            : "badge badge-green"
                      }
                    >
                      {movementBadgeText(
                        vehicleBanner.movement_decision,
                        vehicleBanner.resulting_presence
                      )}
                    </span>
                  </div>
                  <div style={{ fontSize: "1.05rem", fontWeight: 700 }}>
                    {vehicleBanner.owner_summary ?? "Unregistered / Unknown Owner"}
                  </div>
                  <div style={{ fontSize: "0.86rem", color: "var(--text-muted)" }}>
                    Reason: <span className="mono">{vehicleBanner.primary_reason}</span> ·{" "}
                    {formatIstTimestamp(vehicleBanner.scanned_at)}
                  </div>
                </div>
              </div>

              <div className="tv-cert-grid" data-testid="tv-cert-grid">
                {ALL_VEHICLE_DOCS.map((docKind) => {
                  const cert = certByKind.get(docKind);
                  const certTier: ComplianceAlertTier = cert ? cert.tier : "RED";
                  return (
                    <div
                      key={docKind}
                      className={`tv-cert-card ${tierCssClass(certTier)}`}
                      data-testid={`cert-card-${docKind}`}
                    >
                      <div
                        style={{
                          display: "flex",
                          justifyContent: "space-between",
                          alignItems: "center",
                          gap: "0.35rem",
                        }}
                      >
                        <strong style={{ fontSize: "0.82rem" }}>
                          {DOC_DISPLAY_LABELS[docKind]}
                        </strong>
                        <span className={tierBadgeClass(certTier)}>{certTier}</span>
                      </div>
                      <div className="mono" style={{ fontSize: "0.84rem" }}>
                        {cert?.is_exempt
                          ? "MILITARY EXEMPT"
                          : cert?.expiry_date ?? "NO RECORD"}
                      </div>
                      <div style={{ fontSize: "0.78rem", color: "var(--text-secondary)" }}>
                        {formatDaysBadge(cert)}
                      </div>
                    </div>
                  );
                })}
              </div>
            </>
          ) : (
            <div style={{ color: "var(--text-muted)", padding: "1.25rem 0" }}>
              No vehicle ANPR scan recorded yet on {normalizedGate}.
            </div>
          )}
        </section>

        {/* Live Personnel Biometric Feed */}
        <section className="tv-panel" aria-label="Personnel Biometric Gate Feed">
          <div className="card-header" style={{ marginBottom: 0 }}>
            <h2 className="card-title">Live Personnel Biometric Punch</h2>
            {personnelBanner && (
              <span className={tierBadgeClass(personnelBanner.alert_tier)}>
                {movementBadgeText(
                  personnelBanner.decision,
                  personnelBanner.resulting_presence
                )}
              </span>
            )}
          </div>

          {personnelBanner ? (
            <div
              style={{
                display: "flex",
                flexDirection: "column",
                gap: "0.75rem",
                background: "#060b16",
                border: "1px solid var(--border-strong)",
                borderRadius: "0.65rem",
                padding: "1rem",
              }}
            >
              <div className="row-actions" style={{ justifyContent: "space-between" }}>
                <span className="mono" style={{ fontSize: "1.45rem", fontWeight: 900 }}>
                  {personnelBanner.display_pass_code}
                </span>
                <span className="badge badge-neutral">
                  {personnelBanner.device_display_name}
                </span>
              </div>
              <div style={{ fontSize: "1.35rem", fontWeight: 800 }}>
                {personnelBanner.rank_or_title
                  ? `${personnelBanner.rank_or_title} `
                  : ""}
                {personnelBanner.full_name}
              </div>
              <div className="row-actions">
                <span className="badge badge-sky">{personnelBanner.category}</span>
                {personnelBanner.unit_or_org && (
                  <span className="badge badge-neutral">
                    {personnelBanner.unit_or_org}
                  </span>
                )}
                {personnelBanner.ba_check_prompt_required && (
                  <span className="badge badge-red">[BA CHECK REQUIRED]</span>
                )}
              </div>
              <div style={{ fontSize: "0.85rem", color: "var(--text-muted)" }}>
                Decision: <span className="mono">{personnelBanner.decision}</span> ·{" "}
                {formatIstTimestamp(personnelBanner.event_time)}
              </div>
            </div>
          ) : (
            <div style={{ color: "var(--text-muted)", padding: "1.25rem 0" }}>
              No personnel biometric scan recorded yet on {normalizedGate}.
            </div>
          )}

          <div>
            <h3 className="stat-label" style={{ marginBottom: "0.45rem" }}>
              Recent Gate Stream ({recentEvents.length})
            </h3>
            <div style={{ display: "flex", flexDirection: "column", gap: "0.35rem" }}>
              {recentEvents.map((ev) => (
                <div
                  key={ev.event_id}
                  style={{
                    fontSize: "0.8rem",
                    padding: "0.4rem 0.6rem",
                    background: "#070c17",
                    border: "1px solid var(--border-subtle)",
                    borderRadius: "0.4rem",
                    display: "flex",
                    justifyContent: "space-between",
                    gap: "0.5rem",
                  }}
                >
                  <span>
                    {ev.vehicle_banner
                      ? ev.vehicle_banner.headline_banner
                      : ev.personnel_banner
                        ? ev.personnel_banner.headline_text
                        : ev.event_kind}
                  </span>
                  <span className="mono" style={{ color: "var(--text-muted)" }}>
                    {formatIstTimestamp(ev.emitted_at)}
                  </span>
                </div>
              ))}
            </div>
          </div>
        </section>
      </main>
    </div>
  );
}
