import { useMemo, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CodeBlock } from "@astryxdesign/core/CodeBlock";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { buildLocalOriginUrl } from "../api/client";
import type { ColorMode } from "../components/ConsoleProviders";
import { MoonIcon, SearchIcon, ShieldIcon, SunIcon } from "../components/Icons";
import { IafFooter } from "../components/iaf/IafFooter";

interface StationDocsPageProps {
  isAuthenticated: boolean;
  onNavigatePath: (path: string) => void;
  colorMode: ColorMode;
  onToggleColorMode: () => void;
}

interface DocSection {
  id: string;
  title: string;
  badge: string;
  summary: string;
  items: Array<{ heading: string; detail: string }>;
  codeTitle?: string;
  codeLanguage?: string;
  codeSnippet?: string;
}

export function StationDocsPage({
  isAuthenticated,
  onNavigatePath,
  colorMode,
  onToggleColorMode,
}: StationDocsPageProps) {
  const [searchQuery, setSearchQuery] = useState("");
  const currentHost =
    typeof window !== "undefined" && window.location.host
      ? window.location.host
      : "trident.local";
  const mdnsExample = buildLocalOriginUrl("trident.local", "/biometric");

  const sections = useMemo<DocSection[]>(
    () => [
      {
        id: "zero-ip",
        title: "1. Zero-IP LAN Access & mDNS Discovery",
        badge: "NETWORKING",
        summary:
          "How Trident eliminates manual IP configuration across Windows laptops, Linux Mint workstations, and the Ubuntu Core Server.",
        items: [
          {
            heading: "0.0.0.0 Multi-Interface Listening",
            detail:
              "Core Server binds to all active network interfaces (0.0.0.0:8000, Caddy :80/:88/:443). Any cable, switch, or subnet assigned to the server immediately serves traffic without editing server code.",
          },
          {
            heading: "mDNS .local Hostnames (No DNS Server Required)",
            detail: `Avahi broadcasts trident.local, biometric.local, and afs-sulur.local across the station LAN. Open ${mdnsExample} from Windows 10/11 or Linux Mint without typing an IP address.`,
          },
          {
            heading: "Signed UDP LAN Auto-Discovery (Port 43430)",
            detail:
              "Edge workstations broadcast an HMAC-signed discovery probe when their Core Server link drops. If the server IP changes, afs-edge-agent automatically resolves the new IP and updates local Caddy routing.",
          },
        ],
        codeTitle: "Laptop Shortcut & CA Setup (PowerShell)",
        codeLanguage: "powershell",
        codeSnippet:
          ".\\laptop_control.ps1 -Action InstallShortcuts\n" +
          "# Creates Desktop shortcuts for /biometric, /home, /docs, /logs using mDNS.",
      },
      {
        id: "shortcuts",
        title: "2. Editable Local-Only Shortcuts (/biometric & Custom)",
        badge: "SHORTCUTS",
        summary:
          "Route memorable paths like /biometric to the active console, gate view, or a changing local server IP.",
        items: [
          {
            heading: "Default & Built-in Routes",
            detail:
              "/home opens the Workstation Setup & PWA Hub; /docs and /help open this manual; /logs opens authenticated Audit + Live Service Logs; /biometric redirects to the primary dashboard (editable by MASTER_ADMIN).",
          },
          {
            heading: "Strict Local-Only Redirect Guard",
            detail:
              "Custom shortcuts accept only relative console paths (/app/..., /wall/...) or private RFC1918/loopback/.local LAN URLs. External internet domains and public IPs are always rejected.",
          },
          {
            heading: "No Browser Cache Staleness",
            detail:
              "Shortcut redirects return HTTP 307 with Cache-Control: no-store and synchronize to workstation EdgeStore snapshots for Island-Mode resilience.",
          },
        ],
      },
      {
        id: "workstation-setup",
        title: "3. Guided Workstation Setup & PWA Install (/home)",
        badge: "WORKSTATIONS",
        summary:
          "Connect a workstation PC, open /home, select its Gate and FRT terminals, and install the standalone PWA app.",
        items: [
          {
            heading: "Step 1 — Install PWA & Local HTTPS Root CA",
            detail:
              "Download the Local Root CA (.crt) or run the shortcut installer from /home, then click Install Trident PWA App for full-screen desktop operation.",
          },
          {
            heading: "Step 2 — Pick Gate & Workstation Role",
            detail:
              "Sign in inside /home and pick the station gate (G2_MAIN, PASS_SECTION, G5_TECH, etc.) plus workstation code and role.",
          },
          {
            heading: "Step 3 — Bind Quarantined or Registered FRTs",
            detail:
              "Select newly plugged eSSL Earth Face Pro terminals from Pending Approvals or reassign existing FRTs, and optionally sync local USB Breathalyzer filters.",
          },
        ],
      },
      {
        id: "essl-frt",
        title: "4. eSSL Earth Face Pro (ADMS ZAM70-NF70VA) Integration",
        badge: "HARDWARE",
        summary:
          "Native Linux HTTP ADMS push/pull rules enforced across all 38 station terminals.",
        items: [
          {
            heading: "ADMS Server Settings on Terminal",
            detail:
              "Point ADMS Server Port to 80 (or 88). Unregistered terminals are quarantined in Pending Approvals until approved by MASTER_ADMIN.",
          },
          {
            heading: "Bi-Directional 60-Second Cooldown & VerifyModes",
            detail:
              "VerifyMode 1 = Fingerprint, 4 = RFID Card, 15 = Face. Scans within 60 seconds log DUPLICATE_IGNORED; scans >= 60s toggle IN <-> OUT.",
          },
          {
            heading: "Pass Gate Dual-Biometric Approval",
            detail:
              "Pass creation and renewal require an authorized Verifying Officer live Face or Fingerprint scan and immediately log ACCEPTED_IN.",
          },
        ],
      },
      {
        id: "ba-qr",
        title: "5. USB Breathalyzer (SC806) & Offline QR Scanner",
        badge: "PERIPHERALS",
        summary:
          "Workstation-attached ADB Breathalyzer and RAM-only DPDP-23 QR reader operations.",
        items: [
          {
            heading: "USB Breathalyzer Gate & FRT Sync",
            detail:
              "Configure which gate and FRT direction (IN/OUT/BOTH) feed the breathalyzer punch list via /home or the BA Machine tab.",
          },
          {
            heading: "DPDP-23 Aadhaar Redaction",
            detail:
              "QR scanning operates strictly in volatile RAM; raw 12-digit Aadhaar numbers are scrubbed to [Aadhaar Redacted] before storage or logging.",
          },
        ],
      },
      {
        id: "logs-security",
        title: "6. Authenticated Logs (/logs), Audit Chain & Signed Upgrades",
        badge: "SECURITY",
        summary:
          "Tamper-evident forensic ledger, live sanitized Core/Edge logs, and offline .afspkg updates.",
        items: [
          {
            heading: "Role-Scoped /logs Console",
            detail:
              "/logs requires operator sign-in and combines live Core Server logs, Edge Agent workstation logs, Gate Access Transactions, and the SHA-256 Forensic Audit Ledger.",
          },
          {
            heading: "OpenAPI Developer Docs (/api/docs)",
            detail: `Engineers inspecting REST endpoints directly can open /api/docs on ${currentHost}.`,
          },
        ],
      },
    ],
    [currentHost, mdnsExample]
  );

  const filteredSections = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return sections;
    return sections.filter(
      (sec) =>
        sec.title.toLowerCase().includes(q) ||
        sec.summary.toLowerCase().includes(q) ||
        sec.badge.toLowerCase().includes(q) ||
        sec.items.some(
          (item) =>
            item.heading.toLowerCase().includes(q) ||
            item.detail.toLowerCase().includes(q)
        )
    );
  }, [searchQuery, sections]);

  return (
    <VStack gap={4} padding={4} maxWidth={1180} style={{ marginInline: "auto" }}>
      <Card padding={4}>
        <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
          <HStack gap={3} vAlign="center">
            <ShieldIcon width={24} height={24} />
            <VStack gap={0.5}>
              <Heading level={2}>
                Trident Station Documentation &amp; Field Help (/docs)
              </Heading>
              <Text type="supporting" color="secondary">
                100% offline operational handbook for zero-IP access, workstation setup, ADMS terminals, and security compliance.
              </Text>
            </VStack>
          </HStack>
          <HStack gap={2} wrap="wrap">
            <Button
              size="sm"
              variant="secondary"
              icon={colorMode === "dark" ? <SunIcon width={14} height={14} /> : <MoonIcon width={14} height={14} />}
              label={colorMode === "dark" ? "Lite Mode" : "Dark Mode"}
              onClick={onToggleColorMode}
            />
            <Button
              size="sm"
              variant="secondary"
              label="Workstation Home (/home)"
              onClick={() => onNavigatePath("/home")}
            />
            <Button
              size="sm"
              variant="secondary"
              label="Logs (/logs)"
              onClick={() => onNavigatePath("/logs")}
            />
            <Button
              size="sm"
              variant="primary"
              label={isAuthenticated ? "Open Console" : "Sign In"}
              onClick={() => onNavigatePath(isAuthenticated ? "/app/command" : "/login")}
            />
          </HStack>
        </HStack>
      </Card>

      <Card padding={4}>
        <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
          <TextInput
            label="Search Station Documentation"
            value={searchQuery}
            onChange={setSearchQuery}
            placeholder="Search mDNS, /biometric, FRT, Breathalyzer, PWA, logs..."
            hasClear
            width="100%"
          />
          <MetadataList columns="multi">
            <MetadataListItem label="Quick Setup Route">/home</MetadataListItem>
            <MetadataListItem label="Default Dashboard Shortcut">/biometric</MetadataListItem>
            <MetadataListItem label="Authenticated Logs">/logs</MetadataListItem>
            <MetadataListItem label="REST OpenAPI Reference">/api/docs</MetadataListItem>
          </MetadataList>
        </HStack>
      </Card>

      {filteredSections.length === 0 ? (
        <Banner
          status="info"
          title="No Matching Documentation Sections"
          description="Try searching for 'mDNS', 'FRT', 'PWA', 'shortcut', or 'logs'."
          collapsible={false}
        />
      ) : (
        filteredSections.map((sec) => (
          <Card key={sec.id} padding={4}>
            <VStack gap={3}>
              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                <Heading level={3}>{sec.title}</Heading>
                <Badge variant="blue" label={sec.badge} />
              </HStack>
              <Text type="supporting" color="secondary">
                {sec.summary}
              </Text>
              <VStack gap={2}>
                {sec.items.map((item) => (
                  <Card key={item.heading} padding={3} variant="muted">
                    <VStack gap={0.5}>
                      <Text weight="semibold">{item.heading}</Text>
                      <Text type="supporting" color="secondary">
                        {item.detail}
                      </Text>
                    </VStack>
                  </Card>
                ))}
              </VStack>
              {sec.codeSnippet && (
                <CodeBlock
                  title={sec.codeTitle}
                  language={sec.codeLanguage ?? "plaintext"}
                  code={sec.codeSnippet}
                  hasCopyButton
                />
              )}
            </VStack>
          </Card>
        ))
      )}

      <Card padding={3}>
        <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
          <HStack gap={2} vAlign="center">
            <SearchIcon width={16} height={16} />
            <Text type="supporting" color="secondary">
              Need raw API schemas for integration testing?
            </Text>
          </HStack>
          <Button
            size="sm"
            variant="secondary"
            label="Open /api/docs (Swagger UI)"
            onClick={() => {
              window.location.assign("/api/docs");
            }}
          />
        </HStack>
      </Card>

      <IafFooter />
    </VStack>
  );
}
