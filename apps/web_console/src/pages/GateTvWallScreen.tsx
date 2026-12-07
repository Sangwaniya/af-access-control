import { useEffect, useMemo, useRef, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { Text } from "@astryxdesign/core/Text";
import { Theme } from "@astryxdesign/core/theme";
import { HStack } from "@astryxdesign/core/HStack";
import { VStack } from "@astryxdesign/core/VStack";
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
import { defaultThemeSlug, themes } from "../astryx-themes";
import {
  humanCategoryLabel,
  humanGateLabel,
  PLATE_FORMAT_LABELS,
  PUNCH_DECISION_LABELS,
} from "../utils/humanLabels";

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

function formatIstDigitalClock(): string {
  try {
    return (
      new Intl.DateTimeFormat("en-IN", {
        timeZone: "Asia/Kolkata",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
      }).format(new Date()) + " IST"
    );
  } catch {
    return new Date().toISOString().slice(11, 19) + " UTC";
  }
}

function resolveWallToken(
  gateId: string,
  initialToken?: string | null
): string | null {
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
    // Ignore malformed query string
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
  return PUNCH_DECISION_LABELS[decision] ?? decision;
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
): { label: string; variant: "green" | "yellow" | "red" | "cyan" } {
  if (postureLevel === "LEVEL_4_HIGH_ALERT") {
    return { label: "HIGH ALERT", variant: "red" };
  }
  if (postureLevel === "LEVEL_2_DEGRADED_HARDWARE") {
    return { label: "DEGRADED", variant: "yellow" };
  }
  if (postureLevel === "LEVEL_1_EMERGENCY_SCRAMBLE") {
    return { label: "TARANG SHAKTI SCRAMBLE", variant: "red" };
  }
  if (vehicleBanner?.primary_reason.startsWith("HIGH_ALERT_")) {
    return { label: "HIGH ALERT", variant: "red" };
  }
  if (vehicleBanner?.primary_reason.startsWith("DEGRADED_")) {
    return { label: "DEGRADED", variant: "yellow" };
  }
  if (gateId === "G7_TARANG") {
    return { label: "TARANG SHAKTI SCRAMBLE", variant: "cyan" };
  }
  return { label: "STANDARD POSTURE", variant: "green" };
}

function tierCssClass(tier: ComplianceAlertTier): string {
  if (tier === "RED") return "tier-red";
  if (tier === "YELLOW") return "tier-yellow";
  return "tier-green";
}

function tierBadgeVariant(
  tier: ComplianceAlertTier
): "green" | "yellow" | "red" {
  if (tier === "RED") return "red";
  if (tier === "YELLOW") return "yellow";
  return "green";
}

function formatDaysBadge(item: CertificateComplianceItem | undefined): string {
  if (!item) return "NOT CHECKED";
  if (item.is_exempt) return "MILITARY EXEMPT";
  if (item.days_remaining === null) return "MISSING";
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
  const [istClock, setIstClock] = useState<string>(() =>
    formatIstDigitalClock()
  );

  const attemptRef = useRef(0);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setIstClock(formatIstDigitalClock());
    }, 1000);
    return () => {
      window.clearInterval(timer);
    };
  }, []);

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
        setRecentEvents(snap.recent_events.slice(-5).reverse());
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
          // Scoped kiosk contexts skip policy capability fetch silently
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
        if (disposed) return;
        attemptRef.current = 0;
        setWsStatus("ONLINE");
      };

      socket.onmessage = (msg) => {
        if (disposed) return;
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
            setRecentEvents((prev) => [evt, ...prev].slice(0, 5));
          }
        } catch {
          // Ignore malformed WS frames
        }
      };

      socket.onerror = () => {
        if (!disposed) setWsStatus("RECONNECTING");
      };

      socket.onclose = () => {
        if (disposed) return;
        setWsStatus("RECONNECTING");
        scheduleReconnect();
      };
    }

    function scheduleReconnect() {
      if (disposed) return;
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
    if (vehicleBanner) return vehicleBanner.alert_tier;
    if (personnelBanner) return personnelBanner.alert_tier;
    return "GREEN";
  }, [lastBannerKind, personnelBanner, vehicleBanner]);

  const activeHeadline = useMemo(() => {
    if (lastBannerKind === "PERSONNEL" && personnelBanner) {
      return personnelBanner.headline_text;
    }
    if (vehicleBanner) return vehicleBanner.headline_banner;
    if (personnelBanner) return personnelBanner.headline_text;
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
    <Theme theme={themes[defaultThemeSlug]} mode="dark">
      <div className="tv-wall-shell" data-testid="gate-tv-wall">
        <header className="tv-topbar">
          <HStack gap={3} vAlign="center" wrap="wrap">
            <span className="tv-gate-id">{normalizedGate}</span>
            <Badge variant="blue" label={humanGateLabel(normalizedGate)} />
            <Badge variant={posture.variant} label={posture.label} />
            {token?.startsWith("afsk1.") && (
              <Badge variant="cyan" label="WALL KIOSK SCOPED AUTH" />
            )}
          </HStack>
          <HStack gap={2} vAlign="center" wrap="wrap">
            <HStack gap={1} vAlign="center">
              <StatusDot
                variant={wsStatus === "ONLINE" ? "success" : "warning"}
                isPulsing={wsStatus === "ONLINE"}
                label={wsStatus}
              />
              <Badge
                variant={wsStatus === "ONLINE" ? "green" : "yellow"}
                label={wsStatus === "ONLINE" ? "LINK ONLINE" : "RECONNECTING"}
              />
            </HStack>
            <Badge variant="neutral" label={istClock} />
            <Badge
              variant="neutral"
              label={`Updated: ${formatIstTimestamp(lastUpdated)}`}
            />
            {onExitWall && (
              <Button
                size="sm"
                variant="secondary"
                label="Operator Console"
                onClick={onExitWall}
              />
            )}
          </HStack>
        </header>

        {snapshotError && (
          <Banner status="error" title={snapshotError} collapsible={false} />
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
          {lastBannerKind === "VEHICLE" &&
            vehicleBanner?.sentry_halt_required && (
              <Badge variant="red" label="SENTRY HALT MANDATORY" />
            )}
        </section>

        {anyBaCheckRequired && (
          <div className="tv-ba-flash" role="alert">
            [BA CHECK REQUIRED] — SENTRY BREATHALYZER SCREENING MANDATORY
          </div>
        )}

        {latestAlert && (
          <Banner
            status="error"
            collapsible={false}
            title={`WATCHDOG ALERT (${latestAlert.alert_kind}): ${latestAlert.subject_code} ${latestAlert.subject_display_name}`}
            description={latestAlert.detail_message}
          />
        )}

        <main className="tv-main-grid">
          <section
            className="tv-panel"
            aria-label="Vehicle ANPR and Certificate Matrix"
          >
            <HStack hAlign="between" vAlign="center" wrap="wrap">
              <Text weight="bold" size="lg">
                Vehicle ANPR &amp; 5-Certificate Matrix
              </Text>
              {vehicleBanner && (
                <Badge
                  variant={tierBadgeVariant(vehicleBanner.alert_tier)}
                  label={
                    PLATE_FORMAT_LABELS[vehicleBanner.plate_format] ??
                    vehicleBanner.plate_format
                  }
                />
              )}
            </HStack>

            {vehicleBanner ? (
              <VStack gap={3}>
                <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
                  <div
                    className="tv-plate-display"
                    data-testid="tv-plate-display"
                  >
                    {vehicleBanner.plate_display}
                  </div>
                  <VStack gap={1.5}>
                    <HStack gap={2} wrap="wrap">
                      {vehicleBanner.vehicle_pass_code && (
                        <Badge
                          variant="cyan"
                          label={vehicleBanner.vehicle_pass_code}
                        />
                      )}
                      <Badge
                        variant={
                          vehicleBanner.movement_decision === "DUPLICATE_IGNORED"
                            ? "yellow"
                            : vehicleBanner.sentry_halt_required
                              ? "red"
                              : "green"
                        }
                        label={movementBadgeText(
                          vehicleBanner.movement_decision,
                          vehicleBanner.resulting_presence
                        )}
                      />
                    </HStack>
                    <Text size="xl" weight="bold">
                      {vehicleBanner.owner_summary ??
                        "Unregistered / Unknown Owner"}
                    </Text>
                    <Text type="supporting" color="secondary">
                      Reason:{" "}
                      <Text type="code">{vehicleBanner.primary_reason}</Text> ·{" "}
                      {formatIstTimestamp(vehicleBanner.scanned_at)}
                    </Text>
                  </VStack>
                </HStack>

                <div className="tv-cert-grid" data-testid="tv-cert-grid">
                  {ALL_VEHICLE_DOCS.map((docKind) => {
                    const cert = certByKind.get(docKind);
                    const certTier: ComplianceAlertTier = cert
                      ? cert.tier
                      : "RED";
                    return (
                      <div
                        key={docKind}
                        className={`tv-cert-card ${tierCssClass(certTier)}`}
                        data-testid={`cert-card-${docKind}`}
                      >
                        <HStack hAlign="between" vAlign="center" gap={1}>
                          <Text weight="bold" size="sm">
                            {DOC_DISPLAY_LABELS[docKind]}
                          </Text>
                          <Badge
                            variant={tierBadgeVariant(certTier)}
                            label={certTier}
                          />
                        </HStack>
                        <Text type="code" weight="bold">
                          {cert?.is_exempt
                            ? "MILITARY EXEMPT"
                            : cert?.expiry_date ?? "NO RECORD"}
                        </Text>
                        <Text type="supporting" color="secondary">
                          {formatDaysBadge(cert)}
                        </Text>
                      </div>
                    );
                  })}
                </div>
              </VStack>
            ) : (
              <Text color="secondary">
                No vehicle ANPR scan recorded yet on{" "}
                {humanGateLabel(normalizedGate)}.
              </Text>
            )}
          </section>

          <section
            className="tv-panel"
            aria-label="Personnel Biometric Gate Feed"
          >
            <HStack hAlign="between" vAlign="center" wrap="wrap">
              <Text weight="bold" size="lg">
                Live Personnel Biometric Lane
              </Text>
              {personnelBanner && (
                <Badge
                  variant={tierBadgeVariant(personnelBanner.alert_tier)}
                  label={movementBadgeText(
                    personnelBanner.decision,
                    personnelBanner.resulting_presence
                  )}
                />
              )}
            </HStack>

            {personnelBanner ? (
              <VStack
                gap={2}
                padding={3}
                style={{
                  background: "#060b16",
                  border: "1px solid #334155",
                  borderRadius: "0.65rem",
                }}
              >
                <HStack hAlign="between" vAlign="center" wrap="wrap">
                  <Text type="code" size="2xl" weight="bold">
                    {personnelBanner.display_pass_code}
                  </Text>
                  <Badge
                    variant="neutral"
                    label={personnelBanner.device_display_name}
                  />
                </HStack>
                <Text size="xl" weight="bold">
                  {personnelBanner.rank_or_title
                    ? `${personnelBanner.rank_or_title} `
                    : ""}
                  {personnelBanner.full_name}
                </Text>
                <HStack gap={1.5} wrap="wrap">
                  <Badge
                    variant="blue"
                    label={humanCategoryLabel(personnelBanner.category)}
                  />
                  {personnelBanner.unit_or_org && (
                    <Badge
                      variant="neutral"
                      label={personnelBanner.unit_or_org}
                    />
                  )}
                  {personnelBanner.ba_check_prompt_required && (
                    <Badge variant="red" label="[BA CHECK REQUIRED]" />
                  )}
                </HStack>
                <Text type="supporting" color="secondary">
                  Outcome:{" "}
                  {PUNCH_DECISION_LABELS[personnelBanner.decision] ??
                    personnelBanner.decision}{" "}
                  · {formatIstTimestamp(personnelBanner.event_time)}
                </Text>
              </VStack>
            ) : (
              <Text color="secondary">
                No personnel biometric scan recorded yet on{" "}
                {humanGateLabel(normalizedGate)}.
              </Text>
            )}

            <VStack gap={1.5}>
              <Text type="supporting" weight="bold">
                RECENT LANE STREAM ({recentEvents.length})
              </Text>
              <VStack gap={1}>
                {recentEvents.map((ev) => (
                  <HStack
                    key={ev.event_id}
                    hAlign="between"
                    vAlign="center"
                    gap={2}
                    padding={2}
                    style={{
                      background: "#070c17",
                      border: "1px solid #263650",
                      borderRadius: "0.4rem",
                    }}
                  >
                    <Text size="sm" maxLines={1}>
                      {ev.vehicle_banner
                        ? ev.vehicle_banner.headline_banner
                        : ev.personnel_banner
                          ? ev.personnel_banner.headline_text
                          : ev.event_kind}
                    </Text>
                    <Text type="code" size="xsm" color="secondary">
                      {formatIstTimestamp(ev.emitted_at)}
                    </Text>
                  </HStack>
                ))}
              </VStack>
            </VStack>
          </section>
        </main>
      </div>
    </Theme>
  );
}
