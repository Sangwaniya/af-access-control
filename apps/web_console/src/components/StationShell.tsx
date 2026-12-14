import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { motion, useReducedMotion } from "framer-motion";
import { AppShell } from "@astryxdesign/core/AppShell";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { CommandPalette } from "@astryxdesign/core/CommandPalette";
import { HStack } from "@astryxdesign/core/HStack";
import { Kbd } from "@astryxdesign/core/Kbd";
import {
  SideNav,
  SideNavHeading,
  SideNavItem,
  SideNavSection,
} from "@astryxdesign/core/SideNav";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { Text } from "@astryxdesign/core/Text";
import { TopNav } from "@astryxdesign/core/TopNav";
import type { SearchSource, SearchableItem } from "@astryxdesign/core/Typeahead";
import { VStack } from "@astryxdesign/core/VStack";
import { apiRequest } from "../api/client";
import type {
  ActiveGovernanceBootstrapResponse,
  IdentityDetailResponse,
  OperatorMeResponse,
  VehicleDetailResponse,
  VisitorPassResponse,
} from "../api/types";
import type { AppTabId } from "../App";
import { humanCategoryLabel, ROLE_META } from "../utils/humanLabels";
import type { InspectedEntity } from "./EntityInspectorDrawer";
import type { ColorMode } from "./ConsoleProviders";
import {
  BreathalyzerIcon,
  CpuTerminalIcon,
  FormBuilderIcon,
  IdBadgeIcon,
  LogOutIcon,
  MoonIcon,
  RadarIcon,
  SearchIcon,
  ServerStackIcon,
  ShieldIcon,
  SlidersIcon,
  SunIcon,
  VehicleIcon,
  VisitorPassIcon,
} from "./Icons";
import { IafFooter } from "./iaf/IafFooter";
import { StationWelcomeBanner } from "./iaf/StationWelcomeBanner";

export interface NavTabItem {
  id: AppTabId;
  label: string;
  section: "OPERATIONS" | "ADMIN";
}

interface StationShellProps {
  me: OperatorMeResponse;
  token: string;
  governance: ActiveGovernanceBootstrapResponse | null;
  permittedTabs: NavTabItem[];
  activeTab: AppTabId;
  onNavigateTab: (tab: AppTabId) => void;
  onNavigatePath?: (path: string) => void;
  onInspectEntity: (entity: InspectedEntity) => void;
  onLogout: () => void;
  colorMode?: ColorMode;
  onToggleColorMode?: () => void;
  children: ReactNode;
}

interface GlobalSearchAux {
  group: string;
  subtitle: string;
  action:
    | { kind: "TAB"; tab: AppTabId }
    | { kind: "ENTITY"; entity: InspectedEntity };
}

type GlobalSearchItem = SearchableItem<GlobalSearchAux>;

function formatIstClock(): string {
  try {
    return (
      new Intl.DateTimeFormat("en-IN", {
        timeZone: "Asia/Kolkata",
        hour: "2-digit",
        minute: "2-digit",
        second: "2-digit",
        hour12: false,
        hourCycle: "h23",
      }).format(new Date()) + " IST"
    );
  } catch {
    return new Date().toISOString().slice(11, 19) + " UTC";
  }
}

function navIconForTab(id: AppTabId) {
  switch (id) {
    case "command":
      return <RadarIcon width={16} height={16} />;
    case "enrollment":
      return <IdBadgeIcon width={16} height={16} />;
    case "visitors":
      return <VisitorPassIcon width={16} height={16} />;
    case "ba_machine":
      return <BreathalyzerIcon width={16} height={16} />;
    case "vehicles":
      return <VehicleIcon width={16} height={16} />;
    case "search":
      return <SearchIcon width={16} height={16} />;
    case "devices":
      return <CpuTerminalIcon width={16} height={16} />;
    case "users":
      return <IdBadgeIcon width={16} height={16} />;
    case "policy":
      return <SlidersIcon width={16} height={16} />;
    case "forms":
      return <FormBuilderIcon width={16} height={16} />;
    case "pass_cards":
      return <IdBadgeIcon width={16} height={16} />;
    case "audit":
      return <ShieldIcon width={16} height={16} />;
    case "system":
      return <ServerStackIcon width={16} height={16} />;
  }
}

export function StationShell({
  me,
  token,
  governance,
  permittedTabs,
  activeTab,
  onNavigateTab,
  onNavigatePath,
  onInspectEntity,
  onLogout,
  colorMode = "dark",
  onToggleColorMode,
  children,
}: StationShellProps) {
  const [istTime, setIstTime] = useState<string>(() => formatIstClock());
  const [searchOpen, setSearchOpen] = useState(false);
  const [isScrolled, setIsScrolled] = useState(false);
  const prefersReduced = useReducedMotion();
  const entityLookupRef = useRef<Map<string, InspectedEntity>>(new Map());

  useEffect(() => {
    function onScroll() {
      setIsScrolled(window.scrollY > 18);
    }
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);

  useEffect(() => {
    const timer = window.setInterval(() => {
      setIstTime(formatIstClock());
    }, 1000);
    return () => {
      window.clearInterval(timer);
    };
  }, []);

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      const target = e.target as HTMLElement | null;
      const isInputFocused =
        target?.tagName === "INPUT" ||
        target?.tagName === "TEXTAREA" ||
        target?.tagName === "SELECT" ||
        target?.isContentEditable;

      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setSearchOpen(true);
      } else if (e.key === "F2") {
        e.preventDefault();
        setSearchOpen(true);
      } else if (e.key === "/" && !isInputFocused) {
        e.preventDefault();
        setSearchOpen(true);
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
    };
  }, []);

  const tarangProfile = governance?.gate_capabilities.find(
    (g) => g.gate_id === "G7_TARANG"
  );
  const tarangActive =
    tarangProfile?.posture_level === "LEVEL_1_EMERGENCY_SCRAMBLE";

  const highAlertGates = (governance?.gate_capabilities ?? []).filter(
    (g) => g.posture_level === "LEVEL_4_HIGH_ALERT"
  );

  const searchSource = useMemo<SearchSource<GlobalSearchItem>>(() => {
    const navItems: GlobalSearchItem[] = permittedTabs.map((t) => ({
      id: `tab:${t.id}`,
      label: t.label,
      auxiliaryData: {
        group: "Workspaces",
        subtitle: `Jump to ${t.label}`,
        action: { kind: "TAB", tab: t.id },
      },
    }));

    return {
      bootstrap: () => navItems,
      search: async (rawQuery) => {
        const q = rawQuery.trim();
        const lower = q.toLowerCase();
        const matchingNav = navItems.filter((n) =>
          n.label.toLowerCase().includes(lower)
        );
        if (q.length < 2) {
          return matchingNav;
        }

        const [byName, byPass, vehicles, visitors] = await Promise.all([
          apiRequest<IdentityDetailResponse[]>("/api/v1/identities", {
            token,
            params: { full_name: q, limit: 6 },
          }).catch(() => []),
          apiRequest<IdentityDetailResponse[]>("/api/v1/identities", {
            token,
            params: { display_pass_code: q.toUpperCase(), limit: 4 },
          }).catch(() => []),
          apiRequest<VehicleDetailResponse[]>("/api/v1/vehicles", {
            token,
            params: { plate_number: q.toUpperCase(), limit: 5 },
          }).catch(() => []),
          apiRequest<VisitorPassResponse[]>("/api/v1/visitors/passes", {
            token,
            params: { limit: 15 },
          }).catch(() => []),
        ]);

        const seenIds = new Set<string>();
        const identityItems: GlobalSearchItem[] = [];
        for (const p of [...byPass, ...byName]) {
          if (seenIds.has(p.id)) continue;
          seenIds.add(p.id);
          const itemId = `id:${p.id}`;
          const inspected: InspectedEntity = { kind: "IDENTITY", data: p };
          entityLookupRef.current.set(itemId, inspected);
          identityItems.push({
            id: itemId,
            label: `${p.display_pass_code} — ${p.rank_or_title ? `${p.rank_or_title} ` : ""}${p.full_name}`,
            auxiliaryData: {
              group: "Personnel & Passes",
              subtitle: `${humanCategoryLabel(p.category)} · ${p.presence_state}`,
              action: { kind: "ENTITY", entity: inspected },
            },
          });
        }

        const vehicleItems: GlobalSearchItem[] = vehicles.map((v) => {
          const itemId = `veh:${v.id}`;
          const inspected: InspectedEntity = { kind: "VEHICLE", data: v };
          entityLookupRef.current.set(itemId, inspected);
          return {
            id: itemId,
            label: `${v.plate_number_normalized} (${v.vehicle_pass_code})`,
            auxiliaryData: {
              group: "Vehicles & ANPR",
              subtitle: `${v.owner_full_name} · ${v.compliance_report.alert_tier}`,
              action: { kind: "ENTITY", entity: inspected },
            },
          };
        });

        const visitorItems: GlobalSearchItem[] = visitors
          .filter(
            (vp) =>
              vp.visitor_full_name.toLowerCase().includes(lower) ||
              vp.pass_number.toLowerCase().includes(lower)
          )
          .slice(0, 5)
          .map((vp) => {
            const itemId = `vis:${vp.id}`;
            const inspected: InspectedEntity = { kind: "VISITOR_PASS", data: vp };
            entityLookupRef.current.set(itemId, inspected);
            return {
              id: itemId,
              label: `${vp.pass_number} — ${vp.visitor_full_name}`,
              auxiliaryData: {
                group: "Visitors",
                subtitle: `${vp.rfid_card_label ?? "No RFID"} · ${vp.status}`,
                action: { kind: "ENTITY", entity: inspected },
              },
            };
          });

        return [
          ...identityItems,
          ...vehicleItems,
          ...visitorItems,
          ...matchingNav,
        ];
      },
    };
  }, [permittedTabs, token]);

  const opsTabs = permittedTabs.filter((t) => t.section === "OPERATIONS");
  const adminTabs = permittedTabs.filter((t) => t.section === "ADMIN");
  const roleLabel = ROLE_META[me.role]?.label ?? me.role;
  const activeTabLabel =
    permittedTabs.find((t) => t.id === activeTab)?.label ?? "Station Access Control";

  const systemBanner = tarangActive ? (
    <Banner
      status="error"
      container="section"
      collapsible={false}
      title="TARANG SHAKTI EMERGENCY SCRAMBLE ACTIVE (G7_TARANG)"
      description="Emergency surge gate is armed in Bi-Directional mode across assigned terminals."
      endContent={<Badge variant="red" label="LEVEL 1 SCRAMBLE" />}
    />
  ) : highAlertGates.length > 0 ? (
    <Banner
      status="warning"
      container="section"
      collapsible={false}
      title={`High Alert Posture Active on ${highAlertGates.map((g) => g.gate_id).join(", ")}`}
      description="Biometric-only enforcement enabled; RFID cards locked out and Yellow-tier vehicles halted."
    />
  ) : undefined;

  return (
    <>
      <div className="iaf-tricolour-hairline" aria-hidden="true" />
      <div className="iaf-topnav-wrap iaf-grid-backdrop" data-scrolled={isScrolled ? "true" : "false"}>
        <AppShell
        variant="elevated"
        height="fill"
        contentPadding={4}
        banner={systemBanner}
        topNav={
          <TopNav
            label="Station Tactical Status Bar"
            heading={
              <Text
                weight="bold"
                size="base"
                style={{
                  fontFamily: "var(--font-heading)",
                  letterSpacing: "0.03em",
                  color: "var(--iaf-offwhite)",
                }}
              >
                {activeTabLabel}
              </Text>
            }
            centerContent={
              <Button
                size="sm"
                variant="secondary"
                icon={<SearchIcon width={14} height={14} />}
                label="Search Pass / Plate / Visitor..."
                endContent={<Kbd keys="ctrl+k" />}
                onClick={() => setSearchOpen(true)}
              />
            }
            endContent={
              <HStack gap={2} vAlign="center" wrap="wrap">
                <HStack gap={1} vAlign="center">
                  <StatusDot variant="success" label="Local LAN Online" />
                  <Text type="code" size="sm" hasTabularNumbers>
                    {istTime}
                  </Text>
                </HStack>
                {onToggleColorMode && (
                  <Button
                    size="sm"
                    variant="secondary"
                    icon={
                      colorMode === "dark" ? (
                        <SunIcon width={14} height={14} />
                      ) : (
                        <MoonIcon width={14} height={14} />
                      )
                    }
                    label={colorMode === "dark" ? "Lite Mode" : "Dark Mode"}
                    aria-label={
                      colorMode === "dark"
                        ? "Switch to Lite Mode"
                        : "Switch to Dark Mode"
                    }
                    onClick={onToggleColorMode}
                  />
                )}
                <Badge
                  variant="cyan"
                  label={`${me.rank} ${me.full_name} (${me.service_no})`}
                />
                <Badge variant="green" label={roleLabel} />
                {me.can_approve_passes && (
                  <Badge variant="yellow" label="APPROVER" />
                )}
                <Button
                  size="sm"
                  variant="secondary"
                  icon={<LogOutIcon width={14} height={14} />}
                  label="Sign Out"
                  onClick={onLogout}
                />
              </HStack>
            }
          />
        }
        sideNav={
          <SideNav
            collapsible
            resizable={{ defaultWidth: 268, minWidth: 220, maxWidth: 340 }}
            header={
              <SideNavHeading
                heading="Trident Access Management System"
                superheading="Air Force Station Sulur"
                subheading="Unified Biometric & ANPR"
                icon={
                  <img
                    src="/images/iaf/iaf-crest.svg"
                    alt="Official Indian Air Force Crest"
                    style={{ width: 24, height: 24, objectFit: "contain" }}
                  />
                }
              />
            }
            footer={
              <VStack gap={1.5}>
                {onNavigatePath && (
                  <HStack gap={1} wrap="wrap">
                    <Button
                      size="sm"
                      variant="secondary"
                      label="Setup (/home)"
                      onClick={() => onNavigatePath("/home")}
                    />
                    <Button
                      size="sm"
                      variant="secondary"
                      label="Docs (/docs)"
                      onClick={() => onNavigatePath("/docs")}
                    />
                    <Button
                      size="sm"
                      variant="secondary"
                      label="Logs (/logs)"
                      onClick={() => onNavigatePath("/logs")}
                    />
                  </HStack>
                )}
                <Text type="supporting" color="secondary">
                  100% Air-Gapped Ubuntu + Mint LAN
                </Text>
                <Text type="code" size="xsm" color="secondary">
                  Press Ctrl+K or F2 to search
                </Text>
              </VStack>
            }
          >
            <SideNavSection title="Gate & Pass Operations">
              {opsTabs.map((tab) => (
                <SideNavItem
                  key={tab.id}
                  label={tab.label}
                  icon={navIconForTab(tab.id)}
                  isSelected={activeTab === tab.id}
                  onClick={() => onNavigateTab(tab.id)}
                />
              ))}
            </SideNavSection>

            {adminTabs.length > 0 && (
              <SideNavSection title="Station Administration">
                {adminTabs.map((tab) => (
                  <SideNavItem
                    key={tab.id}
                    label={tab.label}
                    icon={navIconForTab(tab.id)}
                    isSelected={activeTab === tab.id}
                    onClick={() => onNavigateTab(tab.id)}
                  />
                ))}
              </SideNavSection>
            )}
          </SideNav>
        }
      >
        <StationWelcomeBanner />
        {prefersReduced ? (
          children
        ) : (
          <motion.div
            key={activeTab}
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.25, ease: [0.22, 1, 0.36, 1] }}
          >
            {children}
          </motion.div>
        )}
        <IafFooter />
      </AppShell>
      </div>

      <CommandPalette<GlobalSearchItem>
        isOpen={searchOpen}
        onOpenChange={setSearchOpen}
        searchSource={searchSource}
        label="Global Pass, Plate & Command Search"
        emptyBootstrapText="Type Service No, Pass Code (.F1/.S1), Vehicle Plate, or Workspace..."
        emptySearchText="No matching personnel, vehicles, or visitors found."
        renderItem={(item) => (
          <HStack hAlign="between" vAlign="center" width="100%" gap={2}>
            <Text weight="semibold">{item.label}</Text>
            {item.auxiliaryData?.subtitle && (
              <Text type="supporting" color="secondary">
                {item.auxiliaryData.subtitle}
              </Text>
            )}
          </HStack>
        )}
        onValueChange={(val) => {
          if (val.startsWith("tab:")) {
            const tab = val.slice(4) as AppTabId;
            onNavigateTab(tab);
          } else {
            const found = entityLookupRef.current.get(val);
            if (found) {
              onInspectEntity(found);
            }
          }
          setSearchOpen(false);
        }}
      />
    </>
  );
}
