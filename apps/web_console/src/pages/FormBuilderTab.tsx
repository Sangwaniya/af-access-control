import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type DragEvent,
} from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { FileInput } from "@astryxdesign/core/FileInput";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { Popover } from "@astryxdesign/core/Popover";
import { Section } from "@astryxdesign/core/Section";
import {
  SegmentedControl,
  SegmentedControlItem,
} from "@astryxdesign/core/SegmentedControl";
import { Selector } from "@astryxdesign/core/Selector";
import { StackItem } from "@astryxdesign/core/Stack";
import { Switch } from "@astryxdesign/core/Switch";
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
  deleteSponsorType,
  formatIstTimestamp,
  listSponsorTypes,
  triggerJsonDownload,
  updateSponsorType,
  upsertSponsorType,
} from "../api/client";
import type {
  FormConfigBundleExport,
  FormConfigBundleItem,
  FormConfigRestoreResponse,
  FormFieldConfig,
  FormFieldInputType,
  FormSectionConfig,
  FormTargetScope,
  FormTemplateResponse,
  FormTemplateSchemaPayload,
  FormTemplateVersionResponse,
  OperatorMeResponse,
  StationCategory,
  StationSponsorTypeResponse,
} from "../api/types";
import { DynamicSchemaPreview } from "../components/DynamicFormFields";
import { ExcelTemplateToolbar } from "../components/ExcelTemplateToolbar";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import {
  FormBuilderFieldCard,
  iconForFieldType,
} from "../components/FormBuilderFieldCard";
import {
  DownloadIcon,
  DragGripIcon,
  EditPencilIcon,
  FormBuilderIcon,
  PlusIcon,
  RefreshIcon,
  TrashIcon,
  UploadIcon,
} from "../components/Icons";
import {
  FIELD_TYPE_OPTIONS,
  FORM_TARGET_META,
  getOrderedSections,
  getRemovedBuiltinFields,
  getVisibleFieldsBySection,
  slugifyFieldKey,
  slugifyTemplateKey,
} from "../utils/formTemplates";
import { humanCategoryLabel } from "../utils/humanLabels";

interface FormBuilderTabProps {
  me: OperatorMeResponse;
  token: string;
  onTemplatesUpdated?: () => Promise<void> | void;
}

type StudioViewMode = "CANVAS" | "PREVIEW" | "HISTORY";
type GroupFilter = "ALL" | "PASS" | "VEHICLE" | "VISITOR" | "OPERATOR";

type DragState =
  | { kind: "FIELD"; fieldKey: string; fromSectionId: string }
  | { kind: "SECTION"; sectionId: string }
  | null;

type DropTarget =
  | {
      kind: "FIELD";
      sectionId: string;
      targetFieldKey: string;
      position: "before" | "after";
    }
  | { kind: "SECTION_END"; sectionId: string }
  | {
      kind: "SECTION_REORDER";
      targetSectionId: string;
      position: "before" | "after";
    }
  | null;

const PASS_TARGET_CATEGORIES: Partial<
  Record<FormTargetScope, StationCategory[]>
> = {
  PASS_MASTER_PERSONNEL: [
    "IAF_SERVING",
    "DEFENCE_CIVILIAN",
    "ALLIED_FORCE_DRDO",
    "DSC_PERSONNEL",
  ],
  PASS_DEPENDENT_FAMILY: ["FAMILY_DEPENDENT"],
  PASS_DOMESTIC_AND_GUEST: ["DOMESTIC_SERVANT", "QUARTER_GUEST"],
  PASS_CONTRACTOR_INSTITUTIONAL: [
    "MES_WORKER",
    "PARTNER_AGENCY",
    "COMMERCIAL_SHOP_MESS",
  ],
  PASS_SCHOOL_AND_VETERAN: ["SCHOOL_GUARDIAN_STUDENT", "EX_SERVICEMAN"],
};

const QUICK_ADD_TYPES: readonly FormFieldInputType[] = [
  "TEXT",
  "ALPHABETIC",
  "NUMBER_INT",
  "DATE",
  "TIME",
  "PHONE",
  "DROPDOWN",
  "BOOLEAN",
  "FILE_UPLOAD",
  "CAMERA_CAPTURE",
];

function normalizeSectionOrders(
  sections: FormSectionConfig[]
): FormSectionConfig[] {
  return [...sections]
    .sort((a, b) => a.order - b.order)
    .map((sec, idx) => ({ ...sec, order: idx }));
}

function normalizeFieldOrders(fields: FormFieldConfig[]): FormFieldConfig[] {
  const bySection = new Map<string, FormFieldConfig[]>();
  for (const fld of fields) {
    const arr = bySection.get(fld.section_id) ?? [];
    arr.push(fld);
    bySection.set(fld.section_id, arr);
  }
  const normalized: FormFieldConfig[] = [];
  for (const arr of bySection.values()) {
    arr.sort((a, b) => a.order - b.order);
    arr.forEach((fld, idx) => normalized.push({ ...fld, order: idx }));
  }
  return normalized;
}

export function FormBuilderTab({
  me,
  token,
  onTemplatesUpdated,
}: FormBuilderTabProps) {
  const [viewMode, setViewMode] = useState<StudioViewMode>("CANVAS");
  const [groupFilter, setGroupFilter] = useState<GroupFilter>("ALL");
  const [templates, setTemplates] = useState<FormTemplateResponse[]>([]);
  const [selectedKey, setSelectedKey] = useState<string>("PASS_MASTER_PERSONNEL");
  const selectedKeyRef = useRef<string>("PASS_MASTER_PERSONNEL");
  selectedKeyRef.current = selectedKey;
  const [versions, setVersions] = useState<FormTemplateVersionResponse[]>([]);
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);

  // Editable draft of the active template
  const [draftTitle, setDraftTitle] = useState("");
  const [draftFormTypeLabel, setDraftFormTypeLabel] = useState("");
  const [draftDescription, setDraftDescription] = useState("");
  const [draftDefaultCategory, setDraftDefaultCategory] =
    useState<StationCategory | null>(null);
  const [draftIsActive, setDraftIsActive] = useState(true);
  const [draftSchema, setDraftSchema] = useState<FormTemplateSchemaPayload | null>(
    null
  );
  const [changeSummary, setChangeSummary] = useState(
    "Updated form layout and custom fields"
  );

  // In-place editing focus targets (Form & Sections)
  const [editingHeaderPart, setEditingHeaderPart] = useState<
    "TITLE" | "TYPE_LABEL" | "DESC" | null
  >(null);
  const [editingSectionPart, setEditingSectionPart] = useState<{
    sectionId: string;
    part: "TITLE" | "DESC";
  } | null>(null);
  const [sectionDraftText, setSectionDraftText] = useState("");
  const [freshAddedFieldKey, setFreshAddedFieldKey] = useState<string | null>(
    null
  );

  // Drag & drop state across sections & fields
  const [dragState, setDragState] = useState<DragState>(null);
  const [dropTarget, setDropTarget] = useState<DropTarget>(null);
  const [moreTypesSectionId, setMoreTypesSectionId] = useState<string | null>(
    null
  );

  // Create new custom form dialog
  const [createOpen, setCreateOpen] = useState(false);
  const [newBaseTarget, setNewBaseTarget] = useState<FormTargetScope>(
    "PASS_CONTRACTOR_INSTITUTIONAL"
  );
  const [newTitle, setNewTitle] = useState("");
  const [newTemplateKey, setNewTemplateKey] = useState("");
  const [newTypeLabel, setNewTypeLabel] = useState("Custom Pass Template");
  const [newDesc, setNewDesc] = useState("");
  const [newDefaultCat, setNewDefaultCat] = useState<StationCategory | "">("");

  // Local config backup & restore state
  const [configBusy, setConfigBusy] = useState(false);
  const [restoreOpen, setRestoreOpen] = useState(false);
  const [restoreFile, setRestoreFile] = useState<File | File[] | null>(null);
  const [restorePreview, setRestorePreview] = useState<FormConfigBundleItem[] | null>(
    null
  );
  const [restoreSummary, setRestoreSummary] = useState(
    "Restored form configuration from local backup"
  );
  const [restoreError, setRestoreError] = useState<string | null>(null);

  // DB Sponsor Classification Catalog Manager
  const [sponsorCatalogOpen, setSponsorCatalogOpen] = useState(false);
  const [sponsorCatalog, setSponsorCatalog] = useState<StationSponsorTypeResponse[]>(
    []
  );
  const [sponsorCatalogBusy, setSponsorCatalogBusy] = useState(false);
  const [newSponsorLabel, setNewSponsorLabel] = useState("");
  const [newSponsorCode, setNewSponsorCode] = useState("");
  const [editingSponsorCode, setEditingSponsorCode] = useState<string | null>(null);
  const [editingSponsorLabel, setEditingSponsorLabel] = useState("");
  const [previewEditingTitle, setPreviewEditingTitle] = useState(false);
  const [previewTitleDraft, setPreviewTitleDraft] = useState("");
  const [previewEditingDesc, setPreviewEditingDesc] = useState(false);
  const [previewDescDraft, setPreviewDescDraft] = useState("");

  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const selectedTemplate = useMemo(
    () =>
      templates.find((t) => t.template_key === selectedKey) ??
      templates[0] ??
      null,
    [templates, selectedKey]
  );

  const hydrateDraftFromTemplate = useCallback((tpl: FormTemplateResponse) => {
    setDraftTitle(tpl.title);
    setDraftFormTypeLabel(tpl.form_type_label);
    setDraftDescription(tpl.description ?? "");
    setDraftDefaultCategory(tpl.default_station_category);
    setDraftIsActive(tpl.is_active);
    setDraftSchema({
      sections: normalizeSectionOrders(tpl.schema_payload.sections),
      fields: normalizeFieldOrders(tpl.schema_payload.fields),
    });
    setEditingHeaderPart(null);
    setEditingSectionPart(null);
    setFreshAddedFieldKey(null);
  }, []);

  const loadTemplates = useCallback(
    async (preferredKey?: string) => {
      setLoading(true);
      try {
        const list = await apiRequest<FormTemplateResponse[]>(
          "/api/v1/forms/templates",
          { token }
        );
        setTemplates(list);
        const targetKey = preferredKey ?? selectedKeyRef.current;
        const chosen =
          list.find((t) => t.template_key === targetKey) ?? list[0] ?? null;
        if (chosen) {
          setSelectedKey(chosen.template_key);
          hydrateDraftFromTemplate(chosen);
        }
      } catch (err) {
        setErrorMsg(formatOperatorError(err, "Failed to load form templates"));
      } finally {
        setLoading(false);
      }
    },
    [token, hydrateDraftFromTemplate]
  );

  const loadVersions = useCallback(
    async (tplKey: string) => {
      try {
        const hist = await apiRequest<FormTemplateVersionResponse[]>(
          `/api/v1/forms/templates/${encodeURIComponent(tplKey)}/versions`,
          { token }
        );
        setVersions(hist);
      } catch {
        setVersions([]);
      }
    },
    [token]
  );

  useEffect(() => {
    void loadTemplates();
  }, [loadTemplates]);

  useEffect(() => {
    if (selectedTemplate) {
      void loadVersions(selectedTemplate.template_key);
    }
  }, [selectedTemplate, loadVersions]);

  const hasUnsavedChanges = useMemo(() => {
    if (!selectedTemplate || !draftSchema) return false;
    return (
      draftTitle.trim() !== selectedTemplate.title.trim() ||
      draftFormTypeLabel.trim() !== selectedTemplate.form_type_label.trim() ||
      (draftDescription.trim() || "") !== (selectedTemplate.description ?? "") ||
      draftDefaultCategory !== selectedTemplate.default_station_category ||
      draftIsActive !== selectedTemplate.is_active ||
      JSON.stringify(draftSchema) !==
        JSON.stringify({
          sections: normalizeSectionOrders(
            selectedTemplate.schema_payload.sections
          ),
          fields: normalizeFieldOrders(selectedTemplate.schema_payload.fields),
        })
    );
  }, [
    selectedTemplate,
    draftSchema,
    draftTitle,
    draftFormTypeLabel,
    draftDescription,
    draftDefaultCategory,
    draftIsActive,
  ]);

  if (me.role !== "MASTER_ADMIN") {
    return (
      <Banner
        status="error"
        title="Super Admin Access Required"
        description="Only MASTER_ADMIN operators can configure dynamic forms, sections, and custom fields."
        collapsible={false}
      />
    );
  }

  const filteredTemplates = templates.filter((tpl) => {
    if (groupFilter === "ALL") return true;
    return FORM_TARGET_META[tpl.base_target].group === groupFilter;
  });

  function handleSelectTemplate(tpl: FormTemplateResponse) {
    setSelectedKey(tpl.template_key);
    hydrateDraftFromTemplate(tpl);
    setErrorMsg(null);
    setStatusMsg(null);
  }

  async function handleSavePublishTemplate() {
    if (!selectedTemplate || !draftSchema) return;
    if (!draftTitle.trim() || !draftFormTypeLabel.trim()) {
      setErrorMsg("Form Title and Form Type Label cannot be empty.");
      return;
    }
    setSaving(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const updated = await apiRequest<FormTemplateResponse>(
        `/api/v1/forms/templates/${encodeURIComponent(selectedTemplate.template_key)}`,
        {
          method: "PUT",
          token,
          body: {
            title: draftTitle.trim(),
            form_type_label: draftFormTypeLabel.trim(),
            description: draftDescription.trim() || null,
            default_station_category: draftDefaultCategory,
            is_active: draftIsActive,
            schema_payload: draftSchema,
            change_summary:
              changeSummary.trim() || "Updated form layout and custom fields",
          },
        }
      );
      setStatusMsg(
        `Published "${updated.title}" (v${updated.version_no}) — updated live across all station forms.`
      );
      await loadTemplates(updated.template_key);
      await loadVersions(updated.template_key);
      await onTemplatesUpdated?.();
    } catch (err) {
      setErrorMsg(
        formatOperatorError(err, "Failed to save and publish form template")
      );
    } finally {
      setSaving(false);
    }
  }

  async function handleResetTemplate() {
    if (!selectedTemplate) return;
    setSaving(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const reset = await apiRequest<FormTemplateResponse>(
        `/api/v1/forms/templates/${encodeURIComponent(selectedTemplate.template_key)}/reset`,
        { method: "POST", token }
      );
      setStatusMsg(
        `Reset "${reset.title}" to factory defaults (v${reset.version_no}).`
      );
      await loadTemplates(reset.template_key);
      await loadVersions(reset.template_key);
      await onTemplatesUpdated?.();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to reset form template"));
    } finally {
      setSaving(false);
    }
  }

  async function handleDeleteCustomTemplate() {
    if (!selectedTemplate || selectedTemplate.is_builtin_default) return;
    setSaving(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      await apiRequest(
        `/api/v1/forms/templates/${encodeURIComponent(selectedTemplate.template_key)}`,
        { method: "DELETE", token }
      );
      setStatusMsg(`Deleted custom form template "${selectedTemplate.title}".`);
      await loadTemplates("PASS_MASTER_PERSONNEL");
      await onTemplatesUpdated?.();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to delete custom template"));
    } finally {
      setSaving(false);
    }
  }

  async function openSponsorCatalog() {
    setSponsorCatalogOpen(true);
    setSponsorCatalogBusy(true);
    setErrorMsg(null);
    try {
      const rows = await listSponsorTypes(false, token);
      setSponsorCatalog(rows);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to load Sponsor Classifications"));
    } finally {
      setSponsorCatalogBusy(false);
    }
  }

  async function handleAddSponsorType() {
    const lbl = newSponsorLabel.trim();
    const code = (newSponsorCode.trim() || slugifyTemplateKey(lbl)).toUpperCase();
    if (!lbl || !code) return;
    setSponsorCatalogBusy(true);
    setErrorMsg(null);
    try {
      await upsertSponsorType(
        { sponsor_code: code, display_name: lbl },
        token
      );
      setNewSponsorLabel("");
      setNewSponsorCode("");
      const rows = await listSponsorTypes(false, token);
      setSponsorCatalog(rows);
      await onTemplatesUpdated?.();
      setStatusMsg(`Added Sponsor Classification "${lbl}".`);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to add Sponsor Classification"));
    } finally {
      setSponsorCatalogBusy(false);
    }
  }

  async function handleRenameSponsorType(sponsorCode: string, nextLabel: string) {
    const cleaned = nextLabel.trim();
    if (!cleaned) {
      setEditingSponsorCode(null);
      return;
    }
    setSponsorCatalogBusy(true);
    setErrorMsg(null);
    try {
      await updateSponsorType(sponsorCode, { display_name: cleaned }, token);
      setEditingSponsorCode(null);
      const rows = await listSponsorTypes(false, token);
      setSponsorCatalog(rows);
      await onTemplatesUpdated?.();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to rename Sponsor Classification"));
    } finally {
      setSponsorCatalogBusy(false);
    }
  }

  async function handleDeleteSponsorType(sponsorCode: string) {
    setSponsorCatalogBusy(true);
    setErrorMsg(null);
    try {
      await deleteSponsorType(sponsorCode, token);
      const rows = await listSponsorTypes(false, token);
      setSponsorCatalog(rows);
      await onTemplatesUpdated?.();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to delete Sponsor Classification"));
    } finally {
      setSponsorCatalogBusy(false);
    }
  }

  async function handleCreateCustomTemplate() {
    if (!newTitle.trim() || !newTemplateKey.trim() || !newTypeLabel.trim()) {
      setErrorMsg("Enter Form Title, Template Key, and Form Type Label.");
      return;
    }
    setSaving(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const created = await apiRequest<FormTemplateResponse>(
        "/api/v1/forms/templates",
        {
          method: "POST",
          token,
          body: {
            template_key: slugifyTemplateKey(newTemplateKey),
            base_target: newBaseTarget,
            title: newTitle.trim(),
            form_type_label: newTypeLabel.trim(),
            description: newDesc.trim() || null,
            default_station_category: newDefaultCat || null,
            is_active: true,
          },
        }
      );
      setCreateOpen(false);
      setNewTitle("");
      setNewTemplateKey("");
      setNewDesc("");
      setStatusMsg(
        `Created custom form "${created.title}". Edit any section or field inline on the canvas below.`
      );
      setViewMode("CANVAS");
      await loadTemplates(created.template_key);
      await onTemplatesUpdated?.();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to create custom template"));
    } finally {
      setSaving(false);
    }
  }

  async function handleExportConfigLocal(templateKey?: string) {
    setConfigBusy(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const qs = templateKey
        ? `?template_key=${encodeURIComponent(templateKey)}`
        : "";
      const bundle = await apiRequest<FormConfigBundleExport>(
        `/api/v1/forms/config-export${qs}`,
        { token }
      );
      const stamp = new Date().toISOString().slice(0, 10);
      const suffix = templateKey ? templateKey.toLowerCase() : "all_forms";
      triggerJsonDownload(`afs_sulur_form_config_${suffix}_${stamp}.json`, bundle);
      setStatusMsg(
        `Downloaded ${bundle.templates.length} form configuration(s) locally as JSON.`
      );
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to export form configuration"));
    } finally {
      setConfigBusy(false);
    }
  }

  async function handlePickRestoreFile(next: File | File[] | null) {
    setRestoreFile(next);
    setRestorePreview(null);
    setRestoreError(null);
    const file = Array.isArray(next) ? next[0] : next;
    if (!file) return;
    try {
      const rawText = await file.text();
      const parsed = JSON.parse(rawText) as unknown;
      if (!parsed || typeof parsed !== "object") {
        throw new Error("Backup file must be a valid JSON object.");
      }
      const obj = parsed as Record<string, unknown>;
      let items: FormConfigBundleItem[] = [];
      if (Array.isArray(obj.templates)) {
        items = obj.templates as FormConfigBundleItem[];
      } else if (
        typeof obj.template_key === "string" &&
        typeof obj.base_target === "string" &&
        obj.schema_payload
      ) {
        items = [obj as unknown as FormConfigBundleItem];
      } else {
        throw new Error(
          "Invalid form config backup: expected { templates: [...] } or exported template object."
        );
      }
      if (items.length === 0) {
        throw new Error("Backup JSON contains zero form templates.");
      }
      for (const item of items) {
        if (
          !item.template_key ||
          !item.base_target ||
          !item.schema_payload ||
          !Array.isArray(item.schema_payload.sections) ||
          !Array.isArray(item.schema_payload.fields)
        ) {
          throw new Error(
            `Malformed template entry in backup JSON (${String(item.template_key ?? "unknown")}).`
          );
        }
      }
      setRestorePreview(items);
    } catch (err) {
      setRestoreError(
        err instanceof Error ? err.message : "Could not parse selected JSON backup file."
      );
    }
  }

  async function handleConfirmRestoreConfig() {
    if (!restorePreview || restorePreview.length === 0) {
      setRestoreError("Select a valid .json config backup file first.");
      return;
    }
    setConfigBusy(true);
    setRestoreError(null);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const result = await apiRequest<FormConfigRestoreResponse>(
        "/api/v1/forms/config-restore",
        {
          method: "POST",
          token,
          body: {
            bundle_format: "AFS_SULUR_FORM_CONFIG_V1",
            templates: restorePreview,
            change_summary:
              restoreSummary.trim() || "Restored form configuration from local backup",
          },
        }
      );
      setRestoreOpen(false);
      setRestoreFile(null);
      setRestorePreview(null);
      await loadTemplates(selectedKeyRef.current);
      await onTemplatesUpdated?.();
      setStatusMsg(
        `Restored ${result.restored_count} template configuration(s) locally (${result.created_count} created, ${result.updated_count} updated).`
      );
    } catch (err) {
      setRestoreError(formatOperatorError(err, "Failed to restore form configuration"));
    } finally {
      setConfigBusy(false);
    }
  }

  // --- Section Inline Mutations ---

  function handleAddSectionInline() {
    if (!draftSchema) return;
    const baseTitle = `Custom Section ${draftSchema.sections.length + 1}`;
    const baseSlug = slugifyFieldKey(baseTitle);
    const existing = new Set(draftSchema.sections.map((s) => s.section_id));
    let uniqueSlug = baseSlug;
    let suffix = 2;
    while (existing.has(uniqueSlug)) {
      uniqueSlug = `${baseSlug}_${suffix}`;
      suffix += 1;
    }
    const nextSec: FormSectionConfig = {
      section_id: uniqueSlug,
      title: baseTitle,
      description: null,
      order: draftSchema.sections.length,
    };
    setDraftSchema({
      ...draftSchema,
      sections: normalizeSectionOrders([...draftSchema.sections, nextSec]),
    });
    setSectionDraftText(baseTitle);
    setEditingSectionPart({ sectionId: uniqueSlug, part: "TITLE" });
  }

  function commitSectionEdit() {
    if (!draftSchema || !editingSectionPart) return;
    const trimmed = sectionDraftText.trim();
    const { sectionId, part } = editingSectionPart;
    setDraftSchema({
      ...draftSchema,
      sections: draftSchema.sections.map((s) => {
        if (s.section_id !== sectionId) return s;
        if (part === "TITLE") {
          return { ...s, title: trimmed || s.title };
        }
        return { ...s, description: trimmed || null };
      }),
    });
    setEditingSectionPart(null);
  }

  function handleReorderSectionDrop(
    draggedSectionId: string,
    targetSectionId: string,
    position: "before" | "after"
  ) {
    if (!draftSchema || draggedSectionId === targetSectionId) return;
    const ordered = getOrderedSections(draftSchema);
    const dragged = ordered.find((s) => s.section_id === draggedSectionId);
    if (!dragged) return;
    const without = ordered.filter((s) => s.section_id !== draggedSectionId);
    const targetIdx = without.findIndex((s) => s.section_id === targetSectionId);
    if (targetIdx < 0) return;
    const insertIdx = position === "after" ? targetIdx + 1 : targetIdx;
    without.splice(insertIdx, 0, dragged);
    setDraftSchema({
      ...draftSchema,
      sections: without.map((s, i) => ({ ...s, order: i })),
    });
  }

  function handleDeleteSection(sectionId: string) {
    if (!draftSchema || draftSchema.sections.length <= 1) return;
    const fallbackSec = draftSchema.sections.find(
      (s) => s.section_id !== sectionId
    );
    if (!fallbackSec) return;
    const movedFields = draftSchema.fields.map((f) =>
      f.section_id === sectionId ? { ...f, section_id: fallbackSec.section_id } : f
    );
    setDraftSchema({
      sections: normalizeSectionOrders(
        draftSchema.sections.filter((s) => s.section_id !== sectionId)
      ),
      fields: normalizeFieldOrders(movedFields),
    });
  }

  // --- Field Inline Mutations + Cross-Section Drag & Drop ---

  function handleQuickAddField(
    sectionId: string,
    fieldType: FormFieldInputType
  ) {
    if (!draftSchema) return;
    const meta =
      FIELD_TYPE_OPTIONS.find((t) => t.value === fieldType) ??
      FIELD_TYPE_OPTIONS[0]!;
    const existingKeys = new Set(draftSchema.fields.map((f) => f.field_key));
    const baseKey = slugifyFieldKey(meta.defaultLabel);
    let uniqueKey = baseKey;
    let suffix = 2;
    while (existingKeys.has(uniqueKey)) {
      uniqueKey = `${baseKey}_${suffix}`;
      suffix += 1;
    }

    const secFields = getVisibleFieldsBySection(draftSchema, sectionId);
    const newField: FormFieldConfig = {
      field_key: uniqueKey,
      source: "CUSTOM",
      label: meta.defaultLabel,
      field_type: fieldType,
      section_id: sectionId,
      order: secFields.length,
      is_required: false,
      is_visible: true,
      is_core_locked: false,
      placeholder:
        fieldType === "DROPDOWN" ||
        fieldType === "BOOLEAN" ||
        fieldType === "FILE_UPLOAD" ||
        fieldType === "CAMERA_CAPTURE"
          ? null
          : `Enter ${meta.shortLabel.toLowerCase()}...`,
      help_text: null,
      options:
        fieldType === "DROPDOWN"
          ? [
              { value: "OPTION_1", label: "Option 1" },
              { value: "OPTION_2", label: "Option 2" },
            ]
          : [],
      min_value: null,
      max_value: null,
      max_length: null,
      regex_pattern: null,
      default_value:
        fieldType === "DROPDOWN"
          ? "OPTION_1"
          : fieldType === "BOOLEAN"
          ? false
          : null,
    };

    setDraftSchema({
      ...draftSchema,
      fields: normalizeFieldOrders([...draftSchema.fields, newField]),
    });
    setFreshAddedFieldKey(uniqueKey);
    setMoreTypesSectionId(null);
  }

  function handleUpdateField(
    fieldKey: string,
    patch: Partial<FormFieldConfig>
  ) {
    if (!draftSchema) return;
    setDraftSchema({
      ...draftSchema,
      fields: draftSchema.fields.map((f) =>
        f.field_key === fieldKey ? { ...f, ...patch } : f
      ),
    });
  }

  function handleDropFieldOnTarget(
    draggedFieldKey: string,
    targetSectionId: string,
    targetFieldKey: string | null,
    position: "before" | "after"
  ) {
    if (!draftSchema) return;
    if (targetFieldKey === draggedFieldKey) return;
    const draggedField = draftSchema.fields.find(
      (f) => f.field_key === draggedFieldKey
    );
    if (!draggedField) return;

    const targetList = getVisibleFieldsBySection(draftSchema, targetSectionId).filter(
      (f) => f.field_key !== draggedFieldKey
    );
    let insertIdx = targetList.length;
    if (targetFieldKey !== null) {
      const idx = targetList.findIndex((f) => f.field_key === targetFieldKey);
      if (idx >= 0) {
        insertIdx = position === "after" ? idx + 1 : idx;
      }
    }

    const updatedDragged: FormFieldConfig = {
      ...draggedField,
      section_id: targetSectionId,
    };
    targetList.splice(insertIdx, 0, updatedDragged);

    const newOrders = new Map<string, { section_id: string; order: number }>();
    targetList.forEach((f, i) =>
      newOrders.set(f.field_key, { section_id: targetSectionId, order: i })
    );

    const updatedFields = draftSchema.fields.map((f) => {
      const entry = newOrders.get(f.field_key);
      if (entry) {
        return { ...f, section_id: entry.section_id, order: entry.order };
      }
      return f;
    });

    setDraftSchema({
      ...draftSchema,
      fields: normalizeFieldOrders(updatedFields),
    });
  }

  function handleRemoveField(fld: FormFieldConfig) {
    if (!draftSchema || fld.is_core_locked) return;
    if (fld.source === "CUSTOM") {
      setDraftSchema({
        ...draftSchema,
        fields: normalizeFieldOrders(
          draftSchema.fields.filter((f) => f.field_key !== fld.field_key)
        ),
      });
    } else {
      setDraftSchema({
        ...draftSchema,
        fields: normalizeFieldOrders(
          draftSchema.fields.map((f) =>
            f.field_key === fld.field_key
              ? { ...f, is_visible: false, is_required: false }
              : f
          )
        ),
      });
    }
  }

  function handleRestoreBuiltinField(fieldKey: string) {
    if (!draftSchema) return;
    const fallbackSec = getOrderedSections(draftSchema)[0]?.section_id;
    setDraftSchema({
      ...draftSchema,
      fields: normalizeFieldOrders(
        draftSchema.fields.map((f) => {
          if (f.field_key !== fieldKey) return f;
          const secExists = draftSchema.sections.some(
            (s) => s.section_id === f.section_id
          );
          return {
            ...f,
            is_visible: true,
            section_id: secExists ? f.section_id : fallbackSec ?? f.section_id,
          };
        })
      ),
    });
  }

  function clearDragState() {
    setDragState(null);
    setDropTarget(null);
  }

  const orderedSections = draftSchema ? getOrderedSections(draftSchema) : [];
  const removedBuiltins = draftSchema ? getRemovedBuiltinFields(draftSchema) : [];
  const availableCategories = selectedTemplate
    ? PASS_TARGET_CATEGORIES[selectedTemplate.base_target] ?? []
    : [];
  const newTargetCategories = PASS_TARGET_CATEGORIES[newBaseTarget] ?? [];

  if (me.role !== "MASTER_ADMIN") {
    return (
      <Banner
        status="warning"
        collapsible={false}
        title="Super Admin Access Required"
        description="Form Builder Studio is restricted strictly to MASTER_ADMIN accounts."
      />
    );
  }

  return (
    <Section variant="transparent" maxWidth={1140}>
      <VStack gap={4}>
        {/* Studio Top Command Bar */}
        <div className="iaf-page-banner">
        <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
          <VStack gap={0.5}>
            <HStack gap={2} vAlign="center" wrap="wrap">
              <Heading level={2}>Form Builder Studio</Heading>
              <Badge label="Visual Studio" variant="blue" />
              {hasUnsavedChanges && (
                <Badge label="Unsaved Changes" variant="yellow" />
              )}
            </HStack>
            <Text type="supporting" color="secondary">
              Click any title, placeholder, or choice to edit inline. Switch field types (including Text to Dropdown) via type pills and drag (::) across sections.
            </Text>
          </VStack>

        <HStack gap={2} wrap="wrap" vAlign="center">
          <Button
            size="sm"
            variant="secondary"
            icon={<DownloadIcon width={14} height={14} />}
            label="Backup All Configs (.json)"
            isLoading={configBusy}
            onClick={() => void handleExportConfigLocal()}
          />
          <Button
            size="sm"
            variant="secondary"
            icon={<UploadIcon width={14} height={14} />}
            label="Restore Config (.json)"
            onClick={() => {
              setRestoreError(null);
              setRestoreFile(null);
              setRestorePreview(null);
              setRestoreOpen(true);
            }}
          />
          <Button
            size="sm"
            variant="secondary"
            label="Sponsor Classifications"
            onClick={() => void openSponsorCatalog()}
          />
          <Button
            size="sm"
            variant="secondary"
            icon={<PlusIcon width={14} height={14} />}
            label="New Pass Category / Form"
            onClick={() => {
              setErrorMsg(null);
              setCreateOpen(true);
            }}
          />
          {hasUnsavedChanges && selectedTemplate && (
            <Button
              size="sm"
              variant="ghost"
              label="Discard"
              onClick={() => hydrateDraftFromTemplate(selectedTemplate)}
            />
          )}
          {selectedTemplate && (
            <Button
              size="sm"
              variant="primary"
              icon={<FormBuilderIcon width={14} height={14} />}
              label={`Save & Publish (v${selectedTemplate.version_no + 1})`}
              isLoading={saving}
              onClick={() => void handleSavePublishTemplate()}
            />
          )}
        </HStack>
      </HStack>
      </div>

      <FeedbackBanner
        statusMsg={statusMsg}
        errorMsg={errorMsg}
        onDismissStatus={() => setStatusMsg(null)}
        onDismissError={() => setErrorMsg(null)}
      />

      {/* Template Picker Bar & View Switcher */}
      <Card padding={3}>
        <VStack gap={2}>
          <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
            <HStack gap={2} vAlign="center" wrap="wrap">
              <SegmentedControl
                label="Filter forms by scope"
                value={groupFilter}
                onChange={(v) => setGroupFilter(v as GroupFilter)}
                size="sm"
              >
                <SegmentedControlItem value="ALL" label="All Forms" />
                <SegmentedControlItem value="PASS" label="Pass Section" />
                <SegmentedControlItem value="VEHICLE" label="Vehicles" />
                <SegmentedControlItem value="VISITOR" label="Visitors" />
                <SegmentedControlItem value="OPERATOR" label="Users" />
              </SegmentedControl>

              <Selector
                placement="below"
                label="Editing Form Template"
                isLabelHidden
                size="sm"
                value={selectedTemplate?.template_key ?? ""}
                onChange={(key) => {
                  const found = templates.find((t) => t.template_key === key);
                  if (found) handleSelectTemplate(found);
                }}
                options={filteredTemplates.map((t) => ({
                  label: `${t.title} (v${t.version_no}${
                    t.is_builtin_default ? "" : " · Custom"
                  })`,
                  value: t.template_key,
                }))}
              />
            </HStack>

            <HStack gap={2} vAlign="center" wrap="wrap">
              <SegmentedControl
                label="Studio Canvas Mode"
                value={viewMode}
                onChange={(v) => setViewMode(v as StudioViewMode)}
                size="sm"
              >
                <SegmentedControlItem value="CANVAS" label="Visual Builder" />
                <SegmentedControlItem value="PREVIEW" label="Live Preview" />
                <SegmentedControlItem value="HISTORY" label="Excel & History" />
              </SegmentedControl>
              <Button
                size="sm"
                variant="ghost"
                icon={<RefreshIcon width={14} height={14} />}
                isIconOnly
                label="Reload Templates"
                isLoading={loading}
                onClick={() => void loadTemplates()}
              />
            </HStack>
          </HStack>
        </VStack>
      </Card>

      {/* VIEW 1: VISUAL IN-PLACE CANVAS */}
      {viewMode === "CANVAS" && selectedTemplate && draftSchema && (
        <VStack gap={3}>
          {/* Click-to-Edit Form Header Banner Card */}
          <Card padding={4} variant="blue">
            <VStack gap={2}>
              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                <HStack gap={2} vAlign="center" wrap="wrap">
                  {editingHeaderPart === "TITLE" ? (
                    <TextInput
                      label="Form Title"
                      isLabelHidden
                      value={draftTitle}
                      onChange={setDraftTitle}
                      onEnter={() => setEditingHeaderPart(null)}
                      onBlur={() => setEditingHeaderPart(null)}
                      onKeyDown={(e) => {
                        if (e.key === "Escape") {
                          setEditingHeaderPart(null);
                        }
                      }}
                      hasAutoFocus
                      width={360}
                    />
                  ) : (
                    <Button
                      variant="ghost"
                      label="Edit form title inline"
                      tooltip="Click to edit form title inline"
                      onClick={() => setEditingHeaderPart("TITLE")}
                    >
                      <HStack gap={1.5} vAlign="center">
                        <Heading level={3}>
                          {draftTitle || "Untitled Form"}
                        </Heading>
                        <EditPencilIcon width={14} height={14} />
                      </HStack>
                    </Button>
                  )}

                  {editingHeaderPart === "TYPE_LABEL" ? (
                    <TextInput
                      label="Form Type Label"
                      isLabelHidden
                      size="sm"
                      value={draftFormTypeLabel}
                      onChange={setDraftFormTypeLabel}
                      onEnter={() => setEditingHeaderPart(null)}
                      onBlur={() => setEditingHeaderPart(null)}
                      hasAutoFocus
                      width={260}
                    />
                  ) : (
                    <Button
                      size="sm"
                      variant="secondary"
                      icon={<EditPencilIcon width={12} height={12} />}
                      label={draftFormTypeLabel || "Set Form Type"}
                      onClick={() => setEditingHeaderPart("TYPE_LABEL")}
                    />
                  )}
                </HStack>

                <HStack gap={1.5} wrap="wrap" vAlign="center">
                  <Badge
                    label={selectedTemplate.template_key}
                    variant="neutral"
                  />
                  <Badge
                    label={`${orderedSections.length} Sections · ${
                      draftSchema.fields.filter((f) => f.is_visible).length
                    } Fields`}
                    variant="green"
                  />
                </HStack>
              </HStack>

              {editingHeaderPart === "DESC" ? (
                <TextInput
                  label="Form Description"
                  isLabelHidden
                  size="sm"
                  value={draftDescription}
                  onChange={setDraftDescription}
                  onEnter={() => setEditingHeaderPart(null)}
                  onBlur={() => setEditingHeaderPart(null)}
                  placeholder="Describe who this form applies to..."
                  hasAutoFocus
                  width="100%"
                />
              ) : (
                <Button
                  size="sm"
                  variant="ghost"
                  icon={<EditPencilIcon width={12} height={12} />}
                  label={
                    draftDescription.trim() ||
                    "Click to add form guidance / subtitle..."
                  }
                  onClick={() => setEditingHeaderPart("DESC")}
                />
              )}

              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                <HStack gap={2} wrap="wrap" vAlign="center">
                  {availableCategories.length > 0 && (
                    <Selector
                      placement="below"
                      size="sm"
                      label="Default Station Category"
                      value={draftDefaultCategory ?? availableCategories[0] ?? ""}
                      onChange={(v) =>
                        setDraftDefaultCategory((v as StationCategory) || null)
                      }
                      options={availableCategories.map((cat) => ({
                        label: humanCategoryLabel(cat),
                        value: cat,
                      }))}
                    />
                  )}
                  {!selectedTemplate.is_builtin_default && (
                    <Switch
                      label="Visible to Operators"
                      value={draftIsActive}
                      onChange={setDraftIsActive}
                    />
                  )}
                </HStack>

                <HStack gap={1.5} wrap="wrap">
                  <ExcelTemplateToolbar
                    templateKey={selectedTemplate.template_key}
                    templateTitle={draftTitle || selectedTemplate.title}
                    token={token}
                  />
                  <Button
                    size="sm"
                    variant="secondary"
                    icon={<DownloadIcon width={14} height={14} />}
                    label="Export Form Config (.json)"
                    isLoading={configBusy}
                    onClick={() =>
                      void handleExportConfigLocal(selectedTemplate.template_key)
                    }
                  />
                  <Button
                    size="sm"
                    variant="secondary"
                    label="Reset Defaults"
                    isLoading={saving}
                    onClick={() => void handleResetTemplate()}
                  />
                  {!selectedTemplate.is_builtin_default && (
                    <Button
                      size="sm"
                      variant="destructive"
                      icon={<TrashIcon width={14} height={14} />}
                      label="Delete Form"
                      isLoading={saving}
                      onClick={() => void handleDeleteCustomTemplate()}
                    />
                  )}
                </HStack>
              </HStack>
            </VStack>
          </Card>

          {/* Draggable & Click-to-Edit Sections */}
          {orderedSections.map((sec, secIdx) => {
            const secFields = getVisibleFieldsBySection(
              draftSchema,
              sec.section_id
            );
            const isSectionDropBefore =
              dropTarget?.kind === "SECTION_REORDER" &&
              dropTarget.targetSectionId === sec.section_id &&
              dropTarget.position === "before";
            const isSectionDropAfter =
              dropTarget?.kind === "SECTION_REORDER" &&
              dropTarget.targetSectionId === sec.section_id &&
              dropTarget.position === "after";
            const isFieldDroppedAtSectionEnd =
              dropTarget?.kind === "SECTION_END" &&
              dropTarget.sectionId === sec.section_id;
            const editingThisSecTitle =
              editingSectionPart?.sectionId === sec.section_id &&
              editingSectionPart.part === "TITLE";
            const editingThisSecDesc =
              editingSectionPart?.sectionId === sec.section_id &&
              editingSectionPart.part === "DESC";

            return (
              <StackItem
                key={sec.section_id}
                as="div"
                style={{ width: "100%" }}
                onDragOver={(e: DragEvent<HTMLElement>) => {
                  e.preventDefault();
                  if (dragState?.kind === "SECTION") {
                    if (dragState.sectionId === sec.section_id) return;
                    const rect = e.currentTarget.getBoundingClientRect();
                    const pos =
                      e.clientY < rect.top + rect.height / 2
                        ? "before"
                        : "after";
                    setDropTarget({
                      kind: "SECTION_REORDER",
                      targetSectionId: sec.section_id,
                      position: pos,
                    });
                  } else if (dragState?.kind === "FIELD") {
                    setDropTarget({
                      kind: "SECTION_END",
                      sectionId: sec.section_id,
                    });
                  }
                }}
                onDrop={(e: DragEvent<HTMLElement>) => {
                  e.preventDefault();
                  if (dragState?.kind === "SECTION") {
                    const pos =
                      dropTarget?.kind === "SECTION_REORDER"
                        ? dropTarget.position
                        : "after";
                    handleReorderSectionDrop(
                      dragState.sectionId,
                      sec.section_id,
                      pos
                    );
                  } else if (dragState?.kind === "FIELD") {
                    handleDropFieldOnTarget(
                      dragState.fieldKey,
                      sec.section_id,
                      null,
                      "after"
                    );
                  }
                  clearDragState();
                }}
              >
                <VStack gap={1}>
                  {isSectionDropBefore && (
                    <Divider variant="strong" label="Drop section here" />
                  )}

                  <Card
                    padding={4}
                    variant={isFieldDroppedAtSectionEnd ? "blue" : "muted"}
                  >
                    <VStack gap={3}>
                      {/* Section Header: :: Drag Handle + Click-to-Edit Title + Actions */}
                      <HStack
                        hAlign="between"
                        vAlign="center"
                        wrap="wrap"
                        gap={2}
                      >
                        <VStack gap={0.5}>
                          <HStack gap={2} vAlign="center" wrap="wrap">
                            <StackItem
                              as="div"
                              draggable={!editingThisSecTitle && !editingThisSecDesc}
                              onDragStart={(e: DragEvent<HTMLElement>) => {
                                e.stopPropagation();
                                setDragState({
                                  kind: "SECTION",
                                  sectionId: sec.section_id,
                                });
                              }}
                              onDragEnd={clearDragState}
                              aria-label={`Drag handle for section ${sec.title}`}
                              style={{
                                cursor: "grab",
                                display: "inline-flex",
                                alignItems: "center",
                                justifyContent: "center",
                              }}
                            >
                              <DragGripIcon width={16} height={16} />
                            </StackItem>

                            <Badge
                              label={`Section ${secIdx + 1}`}
                              variant="blue"
                            />

                            {editingThisSecTitle ? (
                              <TextInput
                                label="Section Title"
                                isLabelHidden
                                size="sm"
                                value={sectionDraftText}
                                onChange={setSectionDraftText}
                                onEnter={commitSectionEdit}
                                onBlur={commitSectionEdit}
                                onKeyDown={(e) => {
                                  if (e.key === "Escape") {
                                    setEditingSectionPart(null);
                                  }
                                }}
                                hasAutoFocus
                                width={280}
                              />
                            ) : (
                              <Button
                                size="sm"
                                variant="ghost"
                                label={`Edit section title ${sec.title}`}
                                tooltip="Click to rename section inline"
                                onClick={() => {
                                  setSectionDraftText(sec.title);
                                  setEditingSectionPart({
                                    sectionId: sec.section_id,
                                    part: "TITLE",
                                  });
                                }}
                              >
                                <HStack gap={1.5} vAlign="center">
                                  <Heading level={4}>{sec.title}</Heading>
                                  <EditPencilIcon width={13} height={13} />
                                </HStack>
                              </Button>
                            )}
                          </HStack>

                          {editingThisSecDesc ? (
                            <TextInput
                              label="Section Description"
                              isLabelHidden
                              size="sm"
                              value={sectionDraftText}
                              onChange={setSectionDraftText}
                              onEnter={commitSectionEdit}
                              onBlur={commitSectionEdit}
                              hasAutoFocus
                              placeholder="Optional section subtitle..."
                              width={360}
                            />
                          ) : (
                            <Button
                              size="sm"
                              variant="ghost"
                              icon={<EditPencilIcon width={11} height={11} />}
                              label={
                                sec.description?.trim() ||
                                "Click to add section guidance..."
                              }
                              onClick={() => {
                                setSectionDraftText(sec.description ?? "");
                                setEditingSectionPart({
                                  sectionId: sec.section_id,
                                  part: "DESC",
                                });
                              }}
                            />
                          )}
                        </VStack>

                        {orderedSections.length > 1 && (
                          <HStack gap={1} vAlign="center">
                            <Button
                              size="sm"
                              variant="destructive"
                              icon={<TrashIcon width={13} height={13} />}
                              label="Remove Section"
                              onClick={() => handleDeleteSection(sec.section_id)}
                            />
                          </HStack>
                        )}
                      </HStack>

                      {/* Section Fields Stack */}
                      {secFields.length === 0 ? (
                        <Card
                          padding={4}
                          variant={isFieldDroppedAtSectionEnd ? "blue" : "default"}
                        >
                          <EmptyState
                            isCompact
                            title={
                              isFieldDroppedAtSectionEnd
                                ? "Release to drop field here"
                                : "No fields in this section yet"
                            }
                            description="Drag (::) any field card here from another section, or click a field type button below."
                          />
                        </Card>
                      ) : (
                        <VStack gap={2}>
                          {secFields.map((fld) => {
                            const dropPos =
                              dropTarget?.kind === "FIELD" &&
                              dropTarget.targetFieldKey === fld.field_key
                                ? dropTarget.position
                                : null;
                            return (
                              <FormBuilderFieldCard
                                key={fld.field_key}
                                field={fld}
                                autoFocusTitle={
                                  freshAddedFieldKey === fld.field_key
                                }
                                dropIndicator={dropPos}
                                onUpdate={(patch) =>
                                  handleUpdateField(fld.field_key, patch)
                                }
                                onRemove={() => handleRemoveField(fld)}
                                onDragStartField={(e) => {
                                  e.stopPropagation();
                                  setDragState({
                                    kind: "FIELD",
                                    fieldKey: fld.field_key,
                                    fromSectionId: sec.section_id,
                                  });
                                }}
                                onDragOverField={(e, pos) => {
                                  if (dragState?.kind !== "FIELD") return;
                                  e.stopPropagation();
                                  setDropTarget({
                                    kind: "FIELD",
                                    sectionId: sec.section_id,
                                    targetFieldKey: fld.field_key,
                                    position: pos,
                                  });
                                }}
                                onDropOnField={(e, pos) => {
                                  if (dragState?.kind !== "FIELD") return;
                                  e.preventDefault();
                                  e.stopPropagation();
                                  handleDropFieldOnTarget(
                                    dragState.fieldKey,
                                    sec.section_id,
                                    fld.field_key,
                                    pos
                                  );
                                  clearDragState();
                                }}
                                onDragEnd={clearDragState}
                              />
                            );
                          })}
                        </VStack>
                      )}

                      {/* Bottom of Section: Quick-Add Type Buttons Palette */}
                      <Card padding={2} variant="default">
                        <HStack gap={1.5} wrap="wrap" vAlign="center">
                          <Text type="supporting" color="secondary">
                            + Add Field:
                          </Text>
                          {QUICK_ADD_TYPES.map((ftype) => {
                            const meta = FIELD_TYPE_OPTIONS.find(
                              (t) => t.value === ftype
                            )!;
                            return (
                              <Button
                                key={ftype}
                                size="sm"
                                variant="secondary"
                                icon={iconForFieldType(ftype)}
                                label={meta.shortLabel}
                                tooltip={`Add a ${meta.label} field to this section`}
                                onClick={() =>
                                  handleQuickAddField(sec.section_id, ftype)
                                }
                              />
                            );
                          })}
                          <Popover
                            placement="above"
                            alignment="end"
                            width={340}
                            padding={3}
                            label="More Field Types"
                            isOpen={moreTypesSectionId === sec.section_id}
                            onOpenChange={(open) =>
                              setMoreTypesSectionId(
                                open ? sec.section_id : null
                              )
                            }
                            content={
                              <VStack gap={2}>
                                <Text weight="semibold">
                                  All Available Input Types
                                </Text>
                                <HStack gap={1} wrap="wrap">
                                  {FIELD_TYPE_OPTIONS.map((opt) => (
                                    <Button
                                      key={opt.value}
                                      size="sm"
                                      variant="secondary"
                                      icon={iconForFieldType(opt.value)}
                                      label={opt.shortLabel}
                                      tooltip={opt.hint}
                                      onClick={() =>
                                        handleQuickAddField(
                                          sec.section_id,
                                          opt.value
                                        )
                                      }
                                    />
                                  ))}
                                </HStack>
                              </VStack>
                            }
                          >
                            <Button
                              size="sm"
                              variant="ghost"
                              label="More Types ▾"
                            />
                          </Popover>
                        </HStack>
                      </Card>
                    </VStack>
                  </Card>

                  {isSectionDropAfter && (
                    <Divider variant="strong" label="Drop section here" />
                  )}
                </VStack>
              </StackItem>
            );
          })}

          {/* Add New Section + Removed Built-Ins */}
          <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
            <Button
              variant="secondary"
              icon={<PlusIcon width={14} height={14} />}
              label="Add New Section to Form"
              onClick={handleAddSectionInline}
            />
            <Button
              variant="primary"
              icon={<FormBuilderIcon width={14} height={14} />}
              label={`Save & Publish Form (v${selectedTemplate.version_no + 1})`}
              isLoading={saving}
              onClick={() => void handleSavePublishTemplate()}
            />
          </HStack>

          {removedBuiltins.length > 0 && (
            <Card padding={4}>
              <VStack gap={2}>
                <HStack hAlign="between" vAlign="center" wrap="wrap">
                  <Heading level={4}>
                    Removed Built-In Fields ({removedBuiltins.length})
                  </Heading>
                  <Text type="supporting" color="secondary">
                    Hidden from users — restore any field back with 1 click
                  </Text>
                </HStack>
                <HStack gap={1.5} wrap="wrap">
                  {removedBuiltins.map((rf) => (
                    <Button
                      key={rf.field_key}
                      size="sm"
                      variant="secondary"
                      icon={<PlusIcon width={13} height={13} />}
                      label={`Restore "${rf.label}"`}
                      onClick={() => handleRestoreBuiltinField(rf.field_key)}
                    />
                  ))}
                </HStack>
              </VStack>
            </Card>
          )}
        </VStack>
      )}

      {/* VIEW 2: DIRECT-EDIT LIVE INTERACTIVE PREVIEW */}
      {viewMode === "PREVIEW" && selectedTemplate && draftSchema && (
        <VStack gap={3}>
          <Card padding={4} variant="blue">
            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <VStack gap={0.5} style={{ flex: "1 1 320px" }}>
                {previewEditingTitle ? (
                  <TextInput
                    label="Form Title"
                    isLabelHidden
                    value={previewTitleDraft}
                    onChange={setPreviewTitleDraft}
                    onEnter={() => {
                      if (previewTitleDraft.trim()) setDraftTitle(previewTitleDraft.trim());
                      setPreviewEditingTitle(false);
                    }}
                    onBlur={() => {
                      if (previewTitleDraft.trim()) setDraftTitle(previewTitleDraft.trim());
                      setPreviewEditingTitle(false);
                    }}
                    hasAutoFocus
                    width={360}
                  />
                ) : (
                  <div
                    className="afs-inline-editable"
                    title="Double-click title to rename"
                    onDoubleClick={() => {
                      setPreviewTitleDraft(draftTitle);
                      setPreviewEditingTitle(true);
                    }}
                  >
                    <Heading level={3}>{draftTitle || selectedTemplate.title}</Heading>
                  </div>
                )}
                {previewEditingDesc ? (
                  <TextInput
                    label="Form Description"
                    isLabelHidden
                    value={previewDescDraft}
                    onChange={setPreviewDescDraft}
                    onEnter={() => {
                      setDraftDescription(previewDescDraft);
                      setPreviewEditingDesc(false);
                    }}
                    onBlur={() => {
                      setDraftDescription(previewDescDraft);
                      setPreviewEditingDesc(false);
                    }}
                    hasAutoFocus
                    width={420}
                  />
                ) : (
                  <div
                    className="afs-inline-editable"
                    title="Double-click description to edit"
                    onDoubleClick={() => {
                      setPreviewDescDraft(draftDescription);
                      setPreviewEditingDesc(true);
                    }}
                  >
                    <Text type="supporting" color="secondary">
                      {draftDescription || "Double-click to add form subtitle"}
                    </Text>
                  </div>
                )}
              </VStack>
            </HStack>
          </Card>
          <DynamicSchemaPreview
            schema={draftSchema}
            token={token}
            targetScope={selectedTemplate.base_target}
            onUpdateField={handleUpdateField}
            onRemoveField={handleRemoveField}
            onQuickAddField={handleQuickAddField}
            onUpdateSection={(sectionId, patch) => {
              if (!draftSchema) return;
              setDraftSchema({
                ...draftSchema,
                sections: draftSchema.sections.map((s) =>
                  s.section_id === sectionId
                    ? {
                        ...s,
                        ...(patch.title !== undefined ? { title: patch.title } : {}),
                        ...(patch.description !== undefined
                          ? { description: patch.description }
                          : {}),
                      }
                    : s
                ),
              });
            }}
            onAddSection={handleAddSectionInline}
          />
        </VStack>
      )}

      {/* VIEW 3: EXCEL WORKBOOK + VERSION AUDIT HISTORY */}
      {viewMode === "HISTORY" && selectedTemplate && draftSchema && (
        <VStack gap={3}>
          <Card padding={4}>
            <VStack gap={3}>
              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                <VStack gap={0.5}>
                  <Heading level={3}>
                    Excel Template (.xlsx) &amp; Publishing Audit
                  </Heading>
                  <Text type="supporting" color="secondary">
                    Download blank .xlsx templates dynamically built from this schema or import bulk rows.
                  </Text>
                </VStack>
                <ExcelTemplateToolbar
                  templateKey={selectedTemplate.template_key}
                  templateTitle={draftTitle || selectedTemplate.title}
                  token={token}
                />
              </HStack>

              <MetadataList columns={3}>
                <MetadataListItem label="Template Key">
                  {selectedTemplate.template_key}
                </MetadataListItem>
                <MetadataListItem label="Form Type">
                  {draftFormTypeLabel}
                </MetadataListItem>
                <MetadataListItem label="Current Version">
                  v{selectedTemplate.version_no}
                </MetadataListItem>
              </MetadataList>

              <Grid columns={{ minWidth: 260, max: 2 }} gap={2} align="end">
                <TextInput
                  label="Version Audit Note"
                  value={changeSummary}
                  onChange={setChangeSummary}
                  isRequired
                />
                <HStack gap={2} hAlign="end" wrap="wrap">
                  <Button
                    variant="secondary"
                    label="Reset to Defaults"
                    isLoading={saving}
                    onClick={() => void handleResetTemplate()}
                  />
                  <Button
                    variant="primary"
                    icon={<FormBuilderIcon width={14} height={14} />}
                    label={`Save & Publish Form (v${selectedTemplate.version_no + 1})`}
                    isLoading={saving}
                    onClick={() => void handleSavePublishTemplate()}
                  />
                </HStack>
              </Grid>
            </VStack>
          </Card>

          {versions.length > 0 && (
            <Card padding={4}>
              <VStack gap={2}>
                <Heading level={4}>Version History</Heading>
                <Table density="compact" hasHover>
                  <TableHeader>
                    <TableRow>
                      <TableHeaderCell>Version</TableHeaderCell>
                      <TableHeaderCell>Form Title</TableHeaderCell>
                      <TableHeaderCell>Change Summary</TableHeaderCell>
                      <TableHeaderCell>Updated By</TableHeaderCell>
                      <TableHeaderCell>Timestamp</TableHeaderCell>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {versions.map((ver) => (
                      <TableRow key={ver.id}>
                        <TableCell>
                          <Badge
                            label={`v${ver.version_no}`}
                            variant={
                              ver.version_no === selectedTemplate.version_no
                                ? "green"
                                : "neutral"
                            }
                          />
                        </TableCell>
                        <TableCell>{ver.title}</TableCell>
                        <TableCell>{ver.change_summary}</TableCell>
                        <TableCell>{ver.created_by_service_no}</TableCell>
                        <TableCell>
                          {formatIstTimestamp(ver.created_at)}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </VStack>
            </Card>
          )}
        </VStack>
      )}

      {/* Lightweight Clone / Create Custom Form Dialog */}
      <Dialog
        isOpen={createOpen}
        onOpenChange={(open) => {
          if (!open) setCreateOpen(false);
        }}
        aria-label="Create Custom Form Template"
      >
        <Layout
          header={
            <DialogHeader
              title="Create New Custom Form"
              onOpenChange={(open) => {
                if (!open) setCreateOpen(false);
              }}
            />
          }
          footer={
            <LayoutFooter>
              <HStack gap={2} hAlign="end">
                <Button
                  variant="ghost"
                  label="Cancel"
                  onClick={() => setCreateOpen(false)}
                />
                <Button
                  variant="primary"
                  label="Create & Open Canvas"
                  isLoading={saving}
                  onClick={() => void handleCreateCustomTemplate()}
                />
              </HStack>
            </LayoutFooter>
          }
        >
          <LayoutContent>
            <VStack gap={3}>
              <Selector
                placement="below"
                label="Base Form / Pass Target"
                value={newBaseTarget}
                onChange={(v) => {
                  const nextTarget = v as FormTargetScope;
                  setNewBaseTarget(nextTarget);
                  const cats = PASS_TARGET_CATEGORIES[nextTarget] ?? [];
                  setNewDefaultCat(cats[0] ?? "");
                }}
                options={(Object.keys(FORM_TARGET_META) as FormTargetScope[]).map(
                  (k) => ({
                    label: FORM_TARGET_META[k].label,
                    value: k,
                  })
                )}
              />
              {newTargetCategories.length > 0 && (
                <Selector
                  placement="below"
                  label="Default Station Category"
                  value={newDefaultCat || newTargetCategories[0] || ""}
                  onChange={(v) => setNewDefaultCat((v as StationCategory) || "")}
                  options={newTargetCategories.map((c) => ({
                    label: humanCategoryLabel(c),
                    value: c,
                  }))}
                />
              )}
              <TextInput
                label="Form Title"
                value={newTitle}
                onChange={(val) => {
                  setNewTitle(val);
                  if (!newTemplateKey) {
                    setNewTemplateKey(slugifyTemplateKey(val));
                  }
                }}
                isRequired
                placeholder="e.g., Temporary Contractor Pass"
              />
              <TextInput
                label="Template Key"
                value={newTemplateKey}
                onChange={(val) => setNewTemplateKey(slugifyTemplateKey(val))}
                isRequired
                placeholder="e.g., TEMP_CONTRACTOR_PASS"
              />
              <TextInput
                label="Form Type Label"
                value={newTypeLabel}
                onChange={setNewTypeLabel}
                isRequired
              />
                <TextInput
                label="Description"
                value={newDesc}
                onChange={setNewDesc}
                isOptional
              />
            </VStack>
          </LayoutContent>
        </Layout>
      </Dialog>

      {/* Local JSON Config Backup Restore Dialog */}
      <Dialog
        isOpen={restoreOpen}
        onOpenChange={(open) => {
          if (!open) setRestoreOpen(false);
        }}
        aria-label="Restore Form Configuration from Local Backup"
      >
        <Layout
          header={
            <DialogHeader
              title="Restore Form Configuration (.json)"
              onOpenChange={(open) => {
                if (!open) setRestoreOpen(false);
              }}
            />
          }
          footer={
            <LayoutFooter>
              <HStack gap={2} hAlign="end">
                <Button
                  variant="ghost"
                  label="Cancel"
                  onClick={() => setRestoreOpen(false)}
                />
                <Button
                  variant="primary"
                  icon={<UploadIcon width={14} height={14} />}
                  label="Restore & Publish Configs"
                  isLoading={configBusy}
                  isDisabled={!restorePreview || restorePreview.length === 0}
                  onClick={() => void handleConfirmRestoreConfig()}
                />
              </HStack>
            </LayoutFooter>
          }
        >
          <LayoutContent>
            <VStack gap={3}>
              <Banner
                status="info"
                title="Offline Air-Gapped Config Backup & Restore"
                description="Select a previously exported AFS Sulur .json form config file to restore sections, custom fields, dropdown choices, and ordering."
                collapsible={false}
              />

              <FeedbackBanner
                errorMsg={restoreError}
                onDismissError={() => setRestoreError(null)}
              />

              <FileInput
                label="Select Exported Form Config (.json)"
                description="Supports either a single template export or a full all-forms backup bundle."
                accept=".json,application/json"
                maxSize={5_242_880}
                value={restoreFile}
                onChange={(files) => void handlePickRestoreFile(files)}
              />

              <TextInput
                label="Restore Audit Summary"
                value={restoreSummary}
                onChange={setRestoreSummary}
                isRequired
              />

              {restorePreview && restorePreview.length > 0 && (
                <VStack gap={2}>
                  <Badge
                    label={`Ready to restore ${restorePreview.length} template(s)`}
                    variant="green"
                  />
                  <Table density="compact" hasHover>
                    <TableHeader>
                      <TableRow>
                        <TableHeaderCell>Template Key</TableHeaderCell>
                        <TableHeaderCell>Title</TableHeaderCell>
                        <TableHeaderCell>Sections</TableHeaderCell>
                        <TableHeaderCell>Fields</TableHeaderCell>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {restorePreview.map((item) => (
                        <TableRow key={item.template_key}>
                          <TableCell>
                            <Text type="code">{item.template_key}</Text>
                          </TableCell>
                          <TableCell>{item.title}</TableCell>
                          <TableCell>{item.schema_payload.sections.length}</TableCell>
                          <TableCell>{item.schema_payload.fields.length}</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </VStack>
              )}
            </VStack>
          </LayoutContent>
        </Layout>
      </Dialog>

      {/* Sponsor Classification Catalog Manager Dialog */}
      <Dialog
        isOpen={sponsorCatalogOpen}
        onOpenChange={(open) => {
          if (!open) setSponsorCatalogOpen(false);
        }}
        width={640}
        aria-label="Manage Sponsor Classifications"
      >
        <Layout
          header={
            <DialogHeader
              title="Sponsor Classifications Catalog"
              subtitle="Add, rename (double-click), or remove Sponsor Classifications without DB migrations."
              onOpenChange={(open) => {
                if (!open) setSponsorCatalogOpen(false);
              }}
            />
          }
          footer={
            <LayoutFooter>
              <HStack hAlign="end" width="100%">
                <Button
                  variant="secondary"
                  label="Done"
                  onClick={() => setSponsorCatalogOpen(false)}
                />
              </HStack>
            </LayoutFooter>
          }
        >
          <LayoutContent>
            <VStack gap={3}>
              <HStack gap={2} vAlign="end" wrap="wrap">
                <TextInput
                  label="Display Label"
                  value={newSponsorLabel}
                  placeholder="e.g., MES Special Works"
                  onChange={(val) => {
                    setNewSponsorLabel(val);
                    if (!newSponsorCode) {
                      setNewSponsorCode(slugifyTemplateKey(val));
                    }
                  }}
                />
                <TextInput
                  label="Catalog Code"
                  value={newSponsorCode}
                  placeholder="e.g., MES_SPECIAL_WORKS"
                  onChange={(val) => setNewSponsorCode(slugifyTemplateKey(val))}
                />
                <Button
                  size="sm"
                  variant="primary"
                  icon={<PlusIcon width={14} height={14} />}
                  label="Add Classification"
                  isLoading={sponsorCatalogBusy}
                  isDisabled={!newSponsorLabel.trim()}
                  onClick={() => void handleAddSponsorType()}
                />
              </HStack>

              <Table density="compact" hasHover>
                <TableHeader>
                  <TableRow>
                    <TableHeaderCell>Code</TableHeaderCell>
                    <TableHeaderCell>Display Label (Double-Click to Rename)</TableHeaderCell>
                    <TableHeaderCell>Action</TableHeaderCell>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {sponsorCatalog.map((item) => (
                    <TableRow key={item.sponsor_code}>
                      <TableCell>
                        <Text type="code" size="sm">
                          {item.sponsor_code}
                        </Text>
                      </TableCell>
                      <TableCell>
                        {editingSponsorCode === item.sponsor_code ? (
                          <TextInput
                            label="Edit Sponsor Display Name"
                            isLabelHidden
                            size="sm"
                            value={editingSponsorLabel}
                            onChange={setEditingSponsorLabel}
                            onEnter={() =>
                              void handleRenameSponsorType(
                                item.sponsor_code,
                                editingSponsorLabel
                              )
                            }
                            onBlur={() =>
                              void handleRenameSponsorType(
                                item.sponsor_code,
                                editingSponsorLabel
                              )
                            }
                            hasAutoFocus
                          />
                        ) : (
                          <div
                            className="afs-inline-editable"
                            onDoubleClick={() => {
                              setEditingSponsorCode(item.sponsor_code);
                              setEditingSponsorLabel(item.display_name);
                            }}
                          >
                            <Text weight="semibold">{item.display_name}</Text>
                          </div>
                        )}
                      </TableCell>
                      <TableCell>
                        {item.sponsor_code !== "AF_PERSONNEL" ? (
                          <Button
                            size="sm"
                            variant="ghost"
                            icon={<TrashIcon width={13} height={13} />}
                            label="Remove"
                            isDisabled={sponsorCatalogBusy}
                            onClick={() =>
                              void handleDeleteSponsorType(item.sponsor_code)
                            }
                          />
                        ) : (
                          <Badge label="Required" variant="neutral" />
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </VStack>
          </LayoutContent>
        </Layout>
      </Dialog>
      </VStack>
    </Section>
  );
}
