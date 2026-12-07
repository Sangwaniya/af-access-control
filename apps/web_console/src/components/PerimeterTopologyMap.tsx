import { useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import type { GateLiveTelemetryItem, LivePresenceSummaryResponse } from "../api/types";
import { RadarIcon, TvIcon } from "./Icons";

export type MapNodeId =
  | "G1_TRICHY"
  | "G2_MAIN"
  | "G3_KADAMPADI"
  | "G4_KV_SCHOOL"
  | "G5_TECH"
  | "G6_WELFARE"
  | "G7_TARANG"
  | "PASS_SECTION";

interface StaticGateMeta {
  id: MapNodeId;
  code: string;
  name: string;
  zoneLabel: string;
  frts: number;
  anpr: number;
  statusLabel: string;
  statusVariant: "green" | "blue" | "yellow" | "red" | "neutral";
  note: string;
  isPerimeterGate: boolean;
}

const NODE_META: Record<MapNodeId, StaticGateMeta> = {
  G1_TRICHY: {
    id: "G1_TRICHY",
    code: "G1",
    name: "Trichy Gate (Highway Entry)",
    zoneLabel: "Highway -> Zone A Funnel",
    frts: 0,
    anpr: 0,
    statusLabel: "HIGHWAY FUNNEL",
    statusVariant: "blue",
    note: "Primary highway intake feeding directly into G2 Main Gate check point.",
    isPerimeterGate: true,
  },
  G2_MAIN: {
    id: "G2_MAIN",
    code: "G2",
    name: "Main Gate (Primary Station Corridor)",
    zoneLabel: "Zone A · Green Domestic & Admin",
    frts: 8,
    anpr: 2,
    statusLabel: "ACTIVE 24x7",
    statusVariant: "green",
    note: "4 Car + 2 Bike + 2 Pedestrian bidirectional FRT lanes. Houses Pass Section Desk inside.",
    isPerimeterGate: true,
  },
  PASS_SECTION: {
    id: "PASS_SECTION",
    code: "PASS",
    name: "Pass Section Desk (Inside G2 Main Gate)",
    zoneLabel: "Indoor Pass & FRT Counter (Inside Base)",
    frts: 2,
    anpr: 0,
    statusLabel: "INDOOR DESK · AUTO-IN",
    statusVariant: "blue",
    note: "Not an outer perimeter gate. Enrolling or punching at Pass Section counts holders INSIDE Zone A.",
    isPerimeterGate: false,
  },
  G3_KADAMPADI: {
    id: "G3_KADAMPADI",
    code: "G3",
    name: "Kadampadi Gate",
    zoneLabel: "Domestic Enclave (North)",
    frts: 1,
    anpr: 0,
    statusLabel: "BIDIRECTIONAL",
    statusVariant: "green",
    note: "Single shared bidirectional pedestrian FRT with 60s anti-passback cooldown.",
    isPerimeterGate: true,
  },
  G4_KV_SCHOOL: {
    id: "G4_KV_SCHOOL",
    code: "G4",
    name: "KV / AF School Gate",
    zoneLabel: "School Enclave (Amber)",
    frts: 3,
    anpr: 0,
    statusLabel: "ACTIVE",
    statusVariant: "yellow",
    note: "High-throughput student, guardian & school bus corridor (Pedestrian, 2W, 4W).",
    isPerimeterGate: true,
  },
  G5_TECH: {
    id: "G5_TECH",
    code: "G5",
    name: "Technical Area Gate",
    zoneLabel: "Zone B / C · Technical & Flight Line",
    frts: 8,
    anpr: 2,
    statusLabel: "RESTRICTED RED",
    statusVariant: "red",
    note: "4 Car + 2 Bike + 2 Pedestrian FRT lanes + dual ANPR. Dual-stage verification enforced.",
    isPerimeterGate: true,
  },
  G6_WELFARE: {
    id: "G6_WELFARE",
    code: "G6",
    name: "Welfare / URC / ECHS Gate",
    zoneLabel: "Zone B / C / Welfare Corridor",
    frts: 3,
    anpr: 0,
    statusLabel: "ACTIVE",
    statusVariant: "red",
    note: "Welfare Complex, URC Canteen & ECHS Polyclinic lanes with veteran fast-track.",
    isPerimeterGate: true,
  },
  G7_TARANG: {
    id: "G7_TARANG",
    code: "G7",
    name: "Tarang Shakti Emergency Gate",
    zoneLabel: "Direct Highway -> Tech Standby",
    frts: 1,
    anpr: 0,
    statusLabel: "STANDBY / SCRAMBLE",
    statusVariant: "neutral",
    note: "Dormant emergency crash/surge corridor toggled under Master Admin emergency scramble.",
    isPerimeterGate: true,
  },
};

interface PerimeterTopologyMapProps {
  summary: LivePresenceSummaryResponse | null;
  selectedGateFilter: string;
  onSelectGateFilter: (gateId: string) => void;
  onOpenWall: (gateId: string) => void;
}

export function PerimeterTopologyMap({
  summary,
  selectedGateFilter,
  onSelectGateFilter,
  onOpenWall,
}: PerimeterTopologyMapProps) {
  const [selectedNode, setSelectedNode] = useState<MapNodeId>("G2_MAIN");
  const meta = NODE_META[selectedNode];
  const liveGate: GateLiveTelemetryItem | undefined = summary?.gate_occupancy?.[selectedNode];

  const handleSelectNode = (nodeId: MapNodeId) => {
    setSelectedNode(nodeId);
  };

  return (
    <Grid columns={{ minWidth: 320, max: 2 }} gap={4}>
      <Card padding={4}>
        <VStack gap={3}>
          <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
            <HStack gap={2} vAlign="center">
              <RadarIcon width={16} height={16} />
              <Heading level={4}>
                AFS Sulur Perimeter Topology &amp; Gate Map (G1–G7 + Pass Section)
              </Heading>
            </HStack>
            <Badge variant="blue" label="Click any node to inspect" />
          </HStack>

          <div className="afs-map-stage">
            <svg
              className="afs-station-svg"
              viewBox="0 0 740 360"
              xmlns="http://www.w3.org/2000/svg"
              role="img"
              aria-label="AFS Sulur Perimeter Gate Map G1 through G7 with Indoor Pass Section"
            >
              {/* Domestic Enclave North */}
              <rect
                x="65"
                y="14"
                width="245"
                height="96"
                rx="6"
                fill="rgba(16, 185, 129, 0.12)"
                stroke="#10b981"
                strokeWidth="1.5"
              />
              <text
                x="188"
                y="38"
                textAnchor="middle"
                fontSize="11"
                fontWeight="800"
                fill="#10b981"
              >
                DOMESTIC ENCLAVE (NORTH)
              </text>
              <text
                x="188"
                y="54"
                textAnchor="middle"
                fontSize="9.5"
                fill="currentColor"
                opacity="0.72"
              >
                Quarters &amp; Local Errands
              </text>

              {/* Trichy Highway */}
              <rect x="40" y="114" width="660" height="36" rx="5" fill="#334155" />
              <line
                x1="55"
                y1="132"
                x2="685"
                y2="132"
                stroke="#e2e8f0"
                strokeWidth="2"
                strokeDasharray="12 10"
              />
              <text
                x="390"
                y="136"
                textAnchor="middle"
                fontSize="12"
                fontWeight="800"
                letterSpacing="3"
                fill="#ffffff"
              >
                TRICHY HIGHWAY
              </text>

              {/* Zone A: Domestic & Admin */}
              <rect
                x="65"
                y="154"
                width="270"
                height="108"
                rx="6"
                fill="rgba(16, 185, 129, 0.10)"
                stroke="#10b981"
                strokeWidth="1.5"
              />
              <text
                x="130"
                y="246"
                textAnchor="middle"
                fontSize="10"
                fontWeight="800"
                fill="#10b981"
              >
                ZONE A: DOMESTIC &amp; ADMIN
              </text>

              {/* School Enclave */}
              <rect
                x="220"
                y="164"
                width="108"
                height="62"
                rx="5"
                fill="rgba(245, 158, 11, 0.16)"
                stroke="#f59e0b"
                strokeWidth="1.5"
              />
              <text
                x="274"
                y="185"
                textAnchor="middle"
                fontSize="9.5"
                fontWeight="800"
                fill="#d97706"
              >
                SCHOOL ENCLAVE
              </text>
              <text
                x="274"
                y="199"
                textAnchor="middle"
                fontSize="8.8"
                fill="currentColor"
                opacity="0.75"
              >
                KV / AF School (3 FRT)
              </text>

              {/* Zone B / C Technical & Flight Line */}
              <path
                d="M 65 266 L 340 266 L 340 154 L 645 154 L 645 344 L 65 344 Z"
                fill="rgba(239, 68, 68, 0.10)"
                stroke="#ef4444"
                strokeWidth="1.5"
              />
              <text
                x="490"
                y="275"
                textAnchor="middle"
                fontSize="12"
                fontWeight="800"
                fill="#ef4444"
              >
                ZONE B / C: TECHNICAL &amp; FLIGHT LINE
              </text>
              <text
                x="490"
                y="293"
                textAnchor="middle"
                fontSize="10"
                fill="currentColor"
                opacity="0.72"
              >
                Strict Biometric + ANPR + Escort Policy
              </text>

              {/* G3 Kadampadi */}
              <g
                className="afs-gate-node"
                role="button"
                tabIndex={0}
                onClick={() => handleSelectNode("G3_KADAMPADI")}
                onKeyDown={(e) => e.key === "Enter" && handleSelectNode("G3_KADAMPADI")}
              >
                <circle
                  cx="92"
                  cy="78"
                  r="17"
                  fill="#047857"
                  stroke={selectedNode === "G3_KADAMPADI" ? "#38bdf8" : "#ffffff"}
                  strokeWidth={selectedNode === "G3_KADAMPADI" ? 3 : 2}
                />
                <text x="92" y="82" textAnchor="middle" fontSize="10.5" fontWeight="800" fill="#fff">
                  G3
                </text>
                <text x="116" y="82" fontSize="10" fontWeight="700" fill="currentColor">
                  Kadampadi ({summary?.gate_occupancy?.G3_KADAMPADI?.inside_now ?? 0})
                </text>
              </g>

              {/* G1 Trichy Entry */}
              <g
                className="afs-gate-node"
                role="button"
                tabIndex={0}
                onClick={() => handleSelectNode("G1_TRICHY")}
                onKeyDown={(e) => e.key === "Enter" && handleSelectNode("G1_TRICHY")}
              >
                <circle
                  cx="92"
                  cy="168"
                  r="15"
                  fill="#1d4ed8"
                  stroke={selectedNode === "G1_TRICHY" ? "#38bdf8" : "#ffffff"}
                  strokeWidth={selectedNode === "G1_TRICHY" ? 3 : 2}
                />
                <text x="92" y="172" textAnchor="middle" fontSize="10" fontWeight="800" fill="#fff">
                  G1
                </text>
                <text x="92" y="195" textAnchor="middle" fontSize="8.8" fontWeight="700" fill="currentColor">
                  Trichy Entry
                </text>
              </g>

              {/* G2 Main Gate */}
              <g
                className="afs-gate-node"
                role="button"
                tabIndex={0}
                onClick={() => handleSelectNode("G2_MAIN")}
                onKeyDown={(e) => e.key === "Enter" && handleSelectNode("G2_MAIN")}
              >
                <circle
                  cx="162"
                  cy="168"
                  r="17"
                  fill="#0f294a"
                  stroke={selectedNode === "G2_MAIN" ? "#38bdf8" : "#ffffff"}
                  strokeWidth={selectedNode === "G2_MAIN" ? 3 : 2}
                />
                <text x="162" y="172" textAnchor="middle" fontSize="10.5" fontWeight="800" fill="#fff">
                  G2
                </text>
                <text x="162" y="196" textAnchor="middle" fontSize="9" fontWeight="800" fill="currentColor">
                  Main Gate ({summary?.gate_occupancy?.G2_MAIN?.inside_now ?? 0})
                </text>
              </g>

              {/* Indoor Pass Section Desk INSIDE Zone A / Main Gate (NOT a perimeter gate) */}
              <g
                className="afs-gate-node"
                role="button"
                tabIndex={0}
                onClick={() => handleSelectNode("PASS_SECTION")}
                onKeyDown={(e) => e.key === "Enter" && handleSelectNode("PASS_SECTION")}
              >
                <rect
                  x="114"
                  y="206"
                  width="96"
                  height="24"
                  rx="4"
                  fill="#1e3a8a"
                  stroke={selectedNode === "PASS_SECTION" ? "#38bdf8" : "#93c5fd"}
                  strokeWidth={selectedNode === "PASS_SECTION" ? 2.5 : 1.5}
                />
                <text x="162" y="221" textAnchor="middle" fontSize="8.5" fontWeight="800" fill="#ffffff">
                  PASS DESK ({summary?.gate_occupancy?.PASS_SECTION?.inside_now ?? 0})
                </text>
              </g>

              {/* G4 KV School */}
              <g
                className="afs-gate-node"
                role="button"
                tabIndex={0}
                onClick={() => handleSelectNode("G4_KV_SCHOOL")}
                onKeyDown={(e) => e.key === "Enter" && handleSelectNode("G4_KV_SCHOOL")}
              >
                <circle
                  cx="274"
                  cy="226"
                  r="15"
                  fill="#d97706"
                  stroke={selectedNode === "G4_KV_SCHOOL" ? "#38bdf8" : "#ffffff"}
                  strokeWidth={selectedNode === "G4_KV_SCHOOL" ? 3 : 2}
                />
                <text x="274" y="230" textAnchor="middle" fontSize="10" fontWeight="800" fill="#fff">
                  G4
                </text>
              </g>

              {/* G5 Tech Gate */}
              <g
                className="afs-gate-node"
                role="button"
                tabIndex={0}
                onClick={() => handleSelectNode("G5_TECH")}
                onKeyDown={(e) => e.key === "Enter" && handleSelectNode("G5_TECH")}
              >
                <circle
                  cx="155"
                  cy="266"
                  r="18"
                  fill="#b91c1c"
                  stroke={selectedNode === "G5_TECH" ? "#38bdf8" : "#ffffff"}
                  strokeWidth={selectedNode === "G5_TECH" ? 3 : 2}
                />
                <text x="155" y="270" textAnchor="middle" fontSize="10.5" fontWeight="800" fill="#fff">
                  G5
                </text>
                <text x="182" y="290" fontSize="10" fontWeight="700" fill="currentColor">
                  Tech Gate ({summary?.gate_occupancy?.G5_TECH?.inside_now ?? 0})
                </text>
              </g>

              {/* G6 Welfare */}
              <g
                className="afs-gate-node"
                role="button"
                tabIndex={0}
                onClick={() => handleSelectNode("G6_WELFARE")}
                onKeyDown={(e) => e.key === "Enter" && handleSelectNode("G6_WELFARE")}
              >
                <circle
                  cx="340"
                  cy="222"
                  r="17"
                  fill="#b91c1c"
                  stroke={selectedNode === "G6_WELFARE" ? "#38bdf8" : "#ffffff"}
                  strokeWidth={selectedNode === "G6_WELFARE" ? 3 : 2}
                />
                <text x="340" y="226" textAnchor="middle" fontSize="10.5" fontWeight="800" fill="#fff">
                  G6
                </text>
                <text x="364" y="226" fontSize="10" fontWeight="700" fill="currentColor">
                  Welfare ({summary?.gate_occupancy?.G6_WELFARE?.inside_now ?? 0})
                </text>
              </g>

              {/* G7 Tarang Shakti */}
              <g
                className="afs-gate-node"
                role="button"
                tabIndex={0}
                onClick={() => handleSelectNode("G7_TARANG")}
                onKeyDown={(e) => e.key === "Enter" && handleSelectNode("G7_TARANG")}
              >
                <circle
                  cx="592"
                  cy="154"
                  r="17"
                  fill="#475569"
                  stroke={selectedNode === "G7_TARANG" ? "#38bdf8" : "#ffffff"}
                  strokeWidth={selectedNode === "G7_TARANG" ? 3 : 2}
                />
                <text x="592" y="158" textAnchor="middle" fontSize="10.5" fontWeight="800" fill="#fff">
                  G7
                </text>
                <text x="592" y="185" textAnchor="middle" fontSize="9.5" fontWeight="700" fill="currentColor">
                  Tarang Shakti ({summary?.gate_occupancy?.G7_TARANG?.inside_now ?? 0})
                </text>
              </g>
            </svg>
          </div>

          <HStack gap={3} wrap="wrap">
            <Badge variant="green" label="Zone A · Domestic & Pass Desk" />
            <Badge variant="yellow" label="School Enclave (G4)" />
            <Badge variant="red" label="Zone B/C · Technical (G5–G6)" />
            <Badge variant="neutral" label="G7 Standby Emergency" />
          </HStack>
        </VStack>
      </Card>

      <Card padding={4}>
        <VStack gap={3}>
          <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
            <Heading level={4}>{meta.name}</Heading>
            <Badge variant={meta.statusVariant} label={meta.statusLabel} />
          </HStack>

          <Text type="supporting" color="secondary">
            {meta.note}
          </Text>

          <MetadataList columns="multi">
            <MetadataListItem label="Security Zone">
              {meta.zoneLabel}
            </MetadataListItem>
            <MetadataListItem label="Terminals (Online / Registered)">
              {liveGate ? `${liveGate.online_frts} / ${liveGate.active_frts}` : `${meta.frts} FRTs`}
            </MetadataListItem>
            <MetadataListItem label="Inside Now (via Node)">
              {String(liveGate?.inside_now ?? 0)}
            </MetadataListItem>
            <MetadataListItem label="Entries Today">
              {String(liveGate?.entries_today ?? 0)}
            </MetadataListItem>
            <MetadataListItem label="Exits Today">
              {String(liveGate?.exits_today ?? 0)}
            </MetadataListItem>
            <MetadataListItem label="Vehicles Inside">
              {String(liveGate?.vehicles_today ?? 0)}
            </MetadataListItem>
          </MetadataList>

          <HStack gap={2} wrap="wrap">
            <Button
              size="sm"
              variant={selectedGateFilter === selectedNode ? "primary" : "secondary"}
              label={
                selectedGateFilter === selectedNode
                  ? "Showing Roster for This Node"
                  : `Filter Inside Roster (${meta.code})`
              }
              onClick={() =>
                onSelectGateFilter(selectedGateFilter === selectedNode ? "" : selectedNode)
              }
            />
            {meta.isPerimeterGate && selectedNode !== "G1_TRICHY" && (
              <Button
                size="sm"
                variant="secondary"
                icon={<TvIcon width={14} height={14} />}
                label="Open 55&quot; Smart TV Wall"
                onClick={() => onOpenWall(selectedNode)}
              />
            )}
          </HStack>
        </VStack>
      </Card>
    </Grid>
  );
}
