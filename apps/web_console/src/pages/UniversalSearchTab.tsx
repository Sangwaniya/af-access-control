import { useCallback, useEffect, useMemo, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import {
  SegmentedControl,
  SegmentedControlItem,
} from "@astryxdesign/core/SegmentedControl";
import { Selector } from "@astryxdesign/core/Selector";
import { StackItem } from "@astryxdesign/core/Stack";
import {
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
} from "@astryxdesign/core/Table";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import {
  apiRequest,
  downloadUniversalSearchExport,
  formatIstTimestamp,
} from "../api/client";
import type {
  FormFieldConfig,
  FormTemplateResponse,
  OperatorMeResponse,
  UniversalSearchCategory,
  UniversalSearchHit,
  UniversalSearchResponse,
} from "../api/types";
import type { AppTabId } from "../App";
import type { InspectedEntity } from "../components/EntityInspectorDrawer";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import { DownloadIcon, RefreshIcon, SearchIcon } from "../components/Icons";
import { fetchInspectedEntity } from "../utils/entityLookup";
import { RESIDENCY_LABELS } from "../utils/humanLabels";

interface UniversalSearchTabProps {
  me: OperatorMeResponse;
  token: string;
  formTemplates?: FormTemplateResponse[];
  refreshSignal?: number;
  onInspectEntity: (entity: InspectedEntity) => void;
  onNavigateTab: (tab: AppTabId) => void;
}

type SearchScopeFilter = "ALL" | UniversalSearchCategory;
type ViewMode = "CARDS" | "TABLE";

const CATEGORY_LABELS: Record<UniversalSearchCategory, string> = {
  IDENTITY: "Personnel & Pass",
  VEHICLE: "Vehicle & ANPR",
  VISITOR_PASS: "Visitor & RFID",
  FORM_TEMPLATE: "Form Template",
  FORM_FIELD: "Form Field",
  BA_CHECK: "BA Machine Check",
  DEVICE: "Device / Terminal",
  OPERATOR: "Console User",
  AUDIT_EVENT: "Audit Event",
};

const QUICK_SEARCH_PRESETS: Array<{ label: string; q: string }> = [
  { label: "Active Passes", q: "ACTIVE" },
  { label: "Suspended", q: "SUSPENDED" },
  { label: "Technical Red Zone", q: "TECHNICAL_RED" },
  { label: "Positive / Refused BA", q: "FAIL" },
  { label: "Custom Form Fields", q: "CUSTOM" },
];

export function UniversalSearchTab({
  me,
  token,
  formTemplates,
  refreshSignal = 0,
  onInspectEntity,
  onNavigateTab,
}: UniversalSearchTabProps) {
  const isMasterAdmin = me.role === "MASTER_ADMIN";

  const [fetchedTemplates, setFetchedTemplates] = useState<
    FormTemplateResponse[]
  >([]);
  const [queryText, setQueryText] = useState("");
  const [scopeFilter, setScopeFilter] = useState<SearchScopeFilter>("ALL");
  const [selectedTemplateKey, setSelectedTemplateKey] = useState<string>("ALL");
  const [selectedFieldKey, setSelectedFieldKey] = useState<string>("ALL");
  const [fieldValueFilter, setFieldValueFilter] = useState("");
  const [unitFilter, setUnitFilter] = useState("");
  const [residencyFilter, setResidencyFilter] = useState<string>("");
  const [presenceFilter, setPresenceFilter] = useState<string>("");
  const [viewMode, setViewMode] = useState<ViewMode>("CARDS");

  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [inspectBusyId, setInspectBusyId] = useState<string | null>(null);
  const [searchResp, setSearchResp] = useState<UniversalSearchResponse | null>(
    null
  );

  useEffect(() => {
    if (formTemplates !== undefined) return;
    let active = true;
    apiRequest<FormTemplateResponse[]>("/api/v1/forms/templates", {
      token,
      params: { active_only: false },
    })
      .then((rows) => {
        if (active && Array.isArray(rows)) {
          setFetchedTemplates(rows);
        }
      })
      .catch(() => {
        // Non-blocking fallback
      });
    return () => {
      active = false;
    };
  }, [formTemplates, token, refreshSignal]);

  const effectiveTemplates = useMemo(
    () => (formTemplates !== undefined ? formTemplates : fetchedTemplates),
    [formTemplates, fetchedTemplates]
  );

  const availableFields = useMemo<
    Array<{ value: string; label: string }>
  >(() => {
    const seen = new Map<string, string>();
    const sourceTemplates =
      selectedTemplateKey !== "ALL"
        ? effectiveTemplates.filter((t) => t.template_key === selectedTemplateKey)
        : effectiveTemplates;

    for (const tpl of sourceTemplates) {
      for (const fld of tpl.schema_payload.fields as FormFieldConfig[]) {
        if (!seen.has(fld.field_key)) {
          const customTag = fld.source === "CUSTOM" ? " [Custom]" : "";
          seen.set(
            fld.field_key,
            `${fld.label}${customTag} · ${fld.field_key}`
          );
        }
      }
    }
    return [
      { value: "ALL", label: "Any Field (Built-in + Custom Form Fields)" },
      ...Array.from(seen.entries())
        .sort((a, b) => a[1].localeCompare(b[1]))
        .map(([k, lbl]) => ({ value: k, label: lbl })),
    ];
  }, [effectiveTemplates, selectedTemplateKey]);

  const executeSearch = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const resp = await apiRequest<UniversalSearchResponse>("/api/v1/search", {
        token,
        params: {
          q: queryText.trim(),
          category: scopeFilter !== "ALL" ? scopeFilter : undefined,
          unit_or_org: unitFilter.trim() || undefined,
          residency_type: residencyFilter || undefined,
          presence_state: presenceFilter || undefined,
          template_key:
            selectedTemplateKey !== "ALL" ? selectedTemplateKey : undefined,
          field_key: selectedFieldKey !== "ALL" ? selectedFieldKey : undefined,
          field_value: fieldValueFilter.trim() || undefined,
          limit: 120,
        },
      });
      setSearchResp(resp);
    } catch (err) {
      setErrorMsg(
        formatOperatorError(err, "Unable to complete station-wide search")
      );
    } finally {
      setLoading(false);
    }
  }, [
    token,
    queryText,
    scopeFilter,
    unitFilter,
    residencyFilter,
    presenceFilter,
    selectedTemplateKey,
    selectedFieldKey,
    fieldValueFilter,
  ]);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      void executeSearch();
    }, 200);
    return () => {
      window.clearTimeout(timer);
    };
  }, [executeSearch, refreshSignal]);

  const scopePills = useMemo<
    Array<{ id: SearchScopeFilter; label: string; count: number }>
  >(() => {
    const counts = searchResp?.counts_by_category ?? {};
    const totalAll = Object.values(counts).reduce((acc, n) => acc + n, 0);
    const items: Array<{
      id: SearchScopeFilter;
      label: string;
      count: number;
    }> = [
      { id: "ALL", label: "All Results", count: totalAll },
      { id: "IDENTITY", label: "Personnel & Passes", count: counts.IDENTITY ?? 0 },
      { id: "VEHICLE", label: "Vehicles", count: counts.VEHICLE ?? 0 },
      { id: "VISITOR_PASS", label: "Visitors & RFID", count: counts.VISITOR_PASS ?? 0 },
      { id: "FORM_TEMPLATE", label: "Forms", count: counts.FORM_TEMPLATE ?? 0 },
      { id: "FORM_FIELD", label: "Form Fields", count: counts.FORM_FIELD ?? 0 },
      { id: "BA_CHECK", label: "BA Checks", count: counts.BA_CHECK ?? 0 },
      { id: "DEVICE", label: "Devices", count: counts.DEVICE ?? 0 },
    ];
    if (isMasterAdmin) {
      items.push(
        { id: "OPERATOR", label: "Users", count: counts.OPERATOR ?? 0 },
        { id: "AUDIT_EVENT", label: "Audit", count: counts.AUDIT_EVENT ?? 0 }
      );
    }
    return items;
  }, [searchResp, isMasterAdmin]);

  async function handleHitAction(hit: UniversalSearchHit) {
    setErrorMsg(null);
    if (
      hit.category === "IDENTITY" ||
      hit.category === "VEHICLE" ||
      hit.category === "VISITOR_PASS"
    ) {
      setInspectBusyId(hit.hit_id);
      try {
        const entity = await fetchInspectedEntity(
          token,
          hit.category,
          hit.entity_id
        );
        onInspectEntity(entity);
      } catch (err) {
        setErrorMsg(formatOperatorError(err, "Unable to load selected record"));
      } finally {
        setInspectBusyId(null);
      }
      return;
    }

    if (hit.category === "BA_CHECK") {
      const subjKind =
        hit.metadata_preview["Subject Kind"] === "VISITOR_PASS"
          ? "VISITOR_PASS"
          : "IDENTITY";
      if (hit.entity_id) {
        setInspectBusyId(hit.hit_id);
        try {
          const entity = await fetchInspectedEntity(
            token,
            subjKind,
            hit.entity_id
          );
          onInspectEntity(entity);
          return;
        } catch {
          // Fall back to opening the BA Machine tab
        } finally {
          setInspectBusyId(null);
        }
      }
      onNavigateTab("ba_machine");
      return;
    }

    if (hit.category === "FORM_FIELD") {
      setScopeFilter("ALL");
      if (hit.form_template_key) {
        setSelectedTemplateKey(hit.form_template_key);
      }
      setSelectedFieldKey(hit.primary_code);
      setQueryText("");
      return;
    }

    if (hit.category === "FORM_TEMPLATE") {
      if (isMasterAdmin) {
        onNavigateTab("forms");
      } else {
        setScopeFilter("ALL");
        setSelectedTemplateKey(hit.primary_code);
      }
      return;
    }

    if (hit.category === "DEVICE") {
      onNavigateTab("devices");
      return;
    }

    if (hit.category === "OPERATOR") {
      onNavigateTab("users");
      return;
    }

    if (hit.category === "AUDIT_EVENT") {
      onNavigateTab("audit");
    }
  }

  function actionLabelForHit(hit: UniversalSearchHit): string {
    switch (hit.category) {
      case "IDENTITY":
      case "VEHICLE":
      case "VISITOR_PASS":
        return "Inspect Record & Custom Fields";
      case "BA_CHECK":
        return "Inspect Subject / BA";
      case "FORM_FIELD":
        return "Filter Records by Field";
      case "FORM_TEMPLATE":
        return isMasterAdmin ? "Open in Form Builder" : "Filter By Form";
      case "DEVICE":
        return "Open Devices Tab";
      case "OPERATOR":
        return "Open Users Tab";
      case "AUDIT_EVENT":
        return "Open Audit Logs";
    }
  }

  function handleResetSearch() {
    setQueryText("");
    setScopeFilter("ALL");
    setSelectedTemplateKey("ALL");
    setSelectedFieldKey("ALL");
    setFieldValueFilter("");
    setUnitFilter("");
    setResidencyFilter("");
    setPresenceFilter("");
  }

  const hits = searchResp?.hits ?? [];

  return (
    <VStack gap={4}>
      <div className="iaf-page-banner">
      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
        <VStack gap={0.5}>
          <Heading level={2}>Universal Station Search</Heading>
          <Text type="supporting" color="secondary">
            Search across passes, vehicles, visitors, dynamic form templates, custom form fields, breathalyzer checks, devices{isMasterAdmin ? ", console users, and audit logs" : ""}
          </Text>
        </VStack>
        <HStack gap={2} wrap="wrap">
          <SegmentedControl
            label="Search Result View Mode"
            value={viewMode}
            onChange={(v) => setViewMode(v as ViewMode)}
          >
            <SegmentedControlItem value="CARDS" label="Detailed Dossiers" />
            <SegmentedControlItem value="TABLE" label="Compact Table" />
          </SegmentedControl>
          <Button
            size="sm"
            variant="secondary"
            icon={<RefreshIcon width={14} height={14} />}
            label="Refresh Search"
            isLoading={loading}
            onClick={() => void executeSearch()}
          />
          <Button
            size="sm"
            variant="secondary"
            icon={<DownloadIcon width={14} height={14} />}
            label="PDF"
            onClick={() =>
              void downloadUniversalSearchExport(
                "pdf",
                {
                  q: queryText.trim() || undefined,
                  category: scopeFilter !== "ALL" ? scopeFilter : undefined,
                  unit_or_org: unitFilter.trim() || undefined,
                  residency_type: residencyFilter || undefined,
                  presence_state: presenceFilter || undefined,
                  template_key:
                    selectedTemplateKey !== "ALL" ? selectedTemplateKey : undefined,
                  field_key: selectedFieldKey !== "ALL" ? selectedFieldKey : undefined,
                  field_value: fieldValueFilter.trim() || undefined,
                },
                token
              )
            }
          />
          <Button
            size="sm"
            variant="secondary"
            label="Word"
            onClick={() =>
              void downloadUniversalSearchExport(
                "docx",
                {
                  q: queryText.trim() || undefined,
                  category: scopeFilter !== "ALL" ? scopeFilter : undefined,
                  unit_or_org: unitFilter.trim() || undefined,
                  residency_type: residencyFilter || undefined,
                  presence_state: presenceFilter || undefined,
                  template_key:
                    selectedTemplateKey !== "ALL" ? selectedTemplateKey : undefined,
                  field_key: selectedFieldKey !== "ALL" ? selectedFieldKey : undefined,
                  field_value: fieldValueFilter.trim() || undefined,
                },
                token
              )
            }
          />
          <Button
            size="sm"
            variant="secondary"
            label="Excel"
            onClick={() =>
              void downloadUniversalSearchExport(
                "xlsx",
                {
                  q: queryText.trim() || undefined,
                  category: scopeFilter !== "ALL" ? scopeFilter : undefined,
                  unit_or_org: unitFilter.trim() || undefined,
                  residency_type: residencyFilter || undefined,
                  presence_state: presenceFilter || undefined,
                  template_key:
                    selectedTemplateKey !== "ALL" ? selectedTemplateKey : undefined,
                  field_key: selectedFieldKey !== "ALL" ? selectedFieldKey : undefined,
                  field_value: fieldValueFilter.trim() || undefined,
                },
                token
              )
            }
          />
        </HStack>
      </HStack>
      </div>

      <FeedbackBanner
        errorMsg={errorMsg}
        onDismissError={() => setErrorMsg(null)}
      />

      {/* Unified Query + Form & Field Deep Filter Card */}
      <Card padding={4}>
        <VStack gap={3}>
          <HStack gap={2} wrap="wrap" vAlign="end">
            <StackItem size="fill">
              <TextInput
                type="search"
                label="Search Anything Across Station"
                value={queryText}
                onChange={setQueryText}
                onEnter={() => void executeSearch()}
                hasClear
                hasAutoFocus
                width="100%"
                startIcon={<SearchIcon width={16} height={16} />}
                placeholder="Type Name, Pass Code, Vehicle Plate, Service No, Custom Form Field, Value, Device, BA Check, Audit..."
              />
            </StackItem>
            <Button
              variant="primary"
              icon={<SearchIcon width={14} height={14} />}
              label="Search"
              isLoading={loading}
              onClick={() => void executeSearch()}
            />
            <Button
              variant="secondary"
              label="Clear All"
              onClick={handleResetSearch}
            />
          </HStack>

          <HStack gap={1.5} wrap="wrap" vAlign="center">
            <Text type="supporting" color="secondary">
              Quick Queries:
            </Text>
            {QUICK_SEARCH_PRESETS.map((preset) => (
              <Button
                key={preset.label}
                size="sm"
                variant={queryText === preset.q ? "primary" : "ghost"}
                label={preset.label}
                onClick={() => setQueryText(preset.q)}
              />
            ))}
          </HStack>

          <Card padding={3} variant="muted">
            <VStack gap={2}>
              <Text weight="semibold">
                Filter by Any Dynamic Form Template &amp; Field
              </Text>
              <Grid columns={{ minWidth: 220, max: 3 }} gap={2}>
                <Selector
                  placement="below"
                  label="Form Template"
                  value={selectedTemplateKey}
                  onChange={(tpl) => {
                    setSelectedTemplateKey(tpl);
                    setSelectedFieldKey("ALL");
                  }}
                  options={[
                    {
                      label: "All Forms & Station Records",
                      value: "ALL",
                    },
                    ...effectiveTemplates.map((t) => ({
                      label: `${t.title} (${t.template_key})`,
                      value: t.template_key,
                    })),
                  ]}
                />
                <Selector
                  placement="below"
                  label="Specific Form Field"
                  value={selectedFieldKey}
                  onChange={setSelectedFieldKey}
                  options={availableFields}
                />
                <TextInput
                  label="Field Value Contains"
                  value={fieldValueFilter}
                  onChange={setFieldValueFilter}
                  isOptional
                  placeholder="Exact or partial custom/built-in answer..."
                />
                <TextInput
                  label="Unit / Squadron / Firm Filter"
                  value={unitFilter}
                  onChange={setUnitFilter}
                  isOptional
                  placeholder="e.g., 43 WING, 5 BRD"
                />
                <Selector
                  placement="below"
                  label="Residency Classification"
                  value={residencyFilter}
                  onChange={(v) => setResidencyFilter(v ?? "")}
                  options={[
                    { value: "", label: "All Residencies" },
                    ...Object.entries(RESIDENCY_LABELS).map(([val, lbl]) => ({
                      value: val,
                      label: lbl,
                    })),
                  ]}
                />
                <Selector
                  placement="below"
                  label="Base Presence State"
                  value={presenceFilter}
                  onChange={(v) => setPresenceFilter(v ?? "")}
                  options={[
                    { value: "", label: "Inside & Outside (All)" },
                    { value: "INSIDE", label: "Currently Inside Base" },
                    { value: "OUTSIDE", label: "Currently Outside Base" },
                  ]}
                />
              </Grid>
            </VStack>
          </Card>

          {/* Interactive Scope Counters */}
          <HStack gap={1.5} wrap="wrap">
            {scopePills.map((pill) => (
              <Button
                key={pill.id}
                size="sm"
                variant={scopeFilter === pill.id ? "primary" : "secondary"}
                label={`${pill.label} (${pill.count})`}
                onClick={() => setScopeFilter(pill.id)}
              />
            ))}
          </HStack>
        </VStack>
      </Card>

      {/* Results Area */}
      {hits.length === 0 ? (
        <Card padding={5}>
          <EmptyState
            icon={<SearchIcon width={28} height={28} />}
            title={loading ? "Searching station records..." : "No Matching Records or Form Fields"}
            description="Try a different keyword, pass code, plate number, or clear the form-field filter."
            actions={
              <Button
                variant="secondary"
                label="Reset Search Filters"
                onClick={handleResetSearch}
              />
            }
          />
        </Card>
      ) : viewMode === "CARDS" ? (
        <Grid columns={{ minWidth: 360, max: 2 }} gap={3}>
          {hits.map((hit) => {
            const customEntries = Object.entries(hit.metadata_preview ?? {});
            return (
              <Card key={hit.hit_id} padding={4}>
                <VStack gap={2}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <HStack gap={1.5} vAlign="center" wrap="wrap">
                      <Badge
                        variant="cyan"
                        label={CATEGORY_LABELS[hit.category] ?? hit.category}
                      />
                      <Badge variant="neutral" label={hit.primary_code} />
                    </HStack>
                    <Badge
                      variant={hit.status_tone}
                      label={hit.status_label}
                    />
                  </HStack>

                  <VStack gap={0.5}>
                    <Heading level={4}>{hit.title}</Heading>
                    <Text type="supporting" color="secondary">
                      {hit.subtitle}
                    </Text>
                    {hit.form_template_title && (
                      <Text type="supporting" color="secondary">
                        Form: {hit.form_template_title} ({hit.form_template_key})
                      </Text>
                    )}
                  </VStack>

                  {hit.highlights.length > 0 && (
                    <Card padding={2} variant="blue">
                      <VStack gap={1}>
                        <Text size="sm" weight="semibold">
                          Matched Query Fields
                        </Text>
                        <MetadataList columns={1}>
                          {hit.highlights.map((hl, idx) => (
                            <MetadataListItem
                              key={`${hit.hit_id}:hl:${hl.field_key}:${idx}`}
                              label={`${hl.field_label}${
                                hl.source === "CUSTOM_FORM_FIELD"
                                  ? " (Custom Form Field)"
                                  : ""
                              }`}
                            >
                              {hl.matched_value}
                            </MetadataListItem>
                          ))}
                        </MetadataList>
                      </VStack>
                    </Card>
                  )}

                  {customEntries.length > 0 && (
                    <Card padding={2} variant="muted">
                      <MetadataList columns={2}>
                        {customEntries.slice(0, 6).map(([k, v]) => (
                          <MetadataListItem key={`${hit.hit_id}:meta:${k}`} label={k}>
                            {v}
                          </MetadataListItem>
                        ))}
                      </MetadataList>
                    </Card>
                  )}

                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <Text type="code" size="xsm" color="secondary">
                      {hit.timestamp_utc
                        ? formatIstTimestamp(hit.timestamp_utc)
                        : "Form Schema Definition"}
                    </Text>
                    <HStack gap={1.5}>
                      <Button
                        size="sm"
                        variant="primary"
                        isLoading={inspectBusyId === hit.hit_id}
                        label={actionLabelForHit(hit)}
                        onClick={() => void handleHitAction(hit)}
                      />
                    </HStack>
                  </HStack>
                </VStack>
              </Card>
            );
          })}
        </Grid>
      ) : (
        <Card padding={4}>
          <VStack gap={2}>
            <Text type="supporting" color="secondary">
              Showing {hits.length} ranked result(s) across selected scope
            </Text>
            <Table hasHover density="compact">
              <TableHeader>
                <TableRow>
                  <TableHeaderCell>Category &amp; Code</TableHeaderCell>
                  <TableHeaderCell>Title &amp; Summary</TableHeaderCell>
                  <TableHeaderCell>Matched Form / Field Data</TableHeaderCell>
                  <TableHeaderCell>Status</TableHeaderCell>
                  <TableHeaderCell>Updated (IST)</TableHeaderCell>
                  <TableHeaderCell>Action</TableHeaderCell>
                </TableRow>
              </TableHeader>
              <TableBody>
                {hits.map((hit) => (
                  <TableRow key={hit.hit_id}>
                    <TableCell>
                      <VStack gap={0.5}>
                        <Badge
                          variant="cyan"
                          label={CATEGORY_LABELS[hit.category] ?? hit.category}
                        />
                        <Text type="code" size="sm" weight="semibold">
                          {hit.primary_code}
                        </Text>
                      </VStack>
                    </TableCell>
                    <TableCell>
                      <VStack gap={0.5}>
                        <Text weight="semibold">{hit.title}</Text>
                        <Text type="supporting" color="secondary">
                          {hit.subtitle}
                        </Text>
                      </VStack>
                    </TableCell>
                    <TableCell>
                      <VStack gap={0.5}>
                        {hit.highlights.length > 0 ? (
                          hit.highlights.slice(0, 3).map((hl, idx) => (
                            <Text key={`${hit.hit_id}:tbl:${idx}`} size="sm">
                              {hl.field_label}: {hl.matched_value}
                            </Text>
                          ))
                        ) : (
                          <Text type="supporting" color="secondary">
                            {hit.form_template_title ?? "—"}
                          </Text>
                        )}
                      </VStack>
                    </TableCell>
                    <TableCell>
                      <Badge variant={hit.status_tone} label={hit.status_label} />
                    </TableCell>
                    <TableCell>
                      <Text type="code" size="sm">
                        {hit.timestamp_utc
                          ? formatIstTimestamp(hit.timestamp_utc)
                          : "—"}
                      </Text>
                    </TableCell>
                    <TableCell>
                      <Button
                        size="sm"
                        variant="secondary"
                        isLoading={inspectBusyId === hit.hit_id}
                        label={actionLabelForHit(hit)}
                        onClick={() => void handleHitAction(hit)}
                      />
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </VStack>
        </Card>
      )}
    </VStack>
  );
}
