import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import QRCode from "qrcode";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import {
  SegmentedControl,
  SegmentedControlItem,
} from "@astryxdesign/core/SegmentedControl";
import { Selector } from "@astryxdesign/core/Selector";
import { Text } from "@astryxdesign/core/Text";
import { TextArea } from "@astryxdesign/core/TextArea";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import {
  createPassCardTemplate,
  deletePassCardTemplate,
  fileToBase64,
  listPassCardTemplates,
  resetPassCardTemplate,
  updatePassCardTemplate,
} from "../api/client";
import type {
  OperatorMeResponse,
  PassCardFieldPlacement,
  PassCardLayoutConfig,
  PassCardTemplateResponse,
} from "../api/types";
import { DirectPrintActions } from "../components/DirectPrintActions";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import { IdBadgeIcon, PrinterIcon } from "../components/Icons";
import { humanCategoryLabel } from "../utils/humanLabels";
import {
  combineDataUrlsToA4PngBase64,
  renderPassCardCanvas,
  SAMPLE_PASS_CARD_DATA,
} from "../utils/passCardRenderer";

const AVAILABLE_STUDIO_FIELDS: readonly { key: string; label: string }[] = [
  { key: "photo", label: "Pass Holder Photograph" },
  { key: "qr_code", label: "Offline QR Seal" },
  { key: "pass_number", label: "Pass Number" },
  { key: "full_name", label: "Full Name" },
  { key: "rank_or_title", label: "Rank / Title" },
  { key: "service_or_emp_no", label: "Service / ID No" },
  { key: "category_label", label: "Category" },
  { key: "residency_label", label: "Residency Classification" },
  { key: "quarter_or_address", label: "Quarter / Address" },
  { key: "unit_or_org", label: "Unit / Firm / Agency" },
  { key: "sponsor_name", label: "Employed By / Sponsor" },
  { key: "phone_number", label: "Contact Mobile" },
  { key: "date_of_birth", label: "Date of Birth" },
  { key: "gender", label: "Gender" },
  { key: "height_cm", label: "Height (cm)" },
  { key: "eye_color", label: "Eye Color" },
  { key: "hair_color", label: "Hair Color" },
  { key: "visible_identification_mark", label: "Visible Identification Mark" },
  { key: "work_type", label: "Occupation / Trade" },
  { key: "work_place", label: "Place of Work" },
  { key: "purpose_or_place", label: "Purpose / Facility" },
  { key: "pv_reference_no", label: "PV Reference & Date" },
  { key: "valid_until", label: "Valid Until Date" },
  { key: "valid_window_text", label: "Validity & 24H Time Window" },
  { key: "access_window", label: "Permitted Shift Hours" },
  { key: "permitted_gates", label: "Permitted Station Gates" },
  { key: "vehicle_reg_summary", label: "Vehicle Permission Summary" },
  { key: "rfid_card_number", label: "RFID Badge Label" },
  { key: "permanent_address", label: "Permanent Address" },
  { key: "remarks", label: "Remarks" },
];

interface PassCardStudioTabProps {
  me: OperatorMeResponse;
  token: string;
}

export function PassCardStudioTab({ me, token }: PassCardStudioTabProps) {
  const [templates, setTemplates] = useState<PassCardTemplateResponse[]>([]);
  const [selectedKey, setSelectedKey] = useState<string>("");
  const [draftTitle, setDraftTitle] = useState("");
  const [draftDescription, setDraftDescription] = useState("");
  const [draftLayout, setDraftLayout] = useState<PassCardLayoutConfig | null>(null);
  const [activeSide, setActiveSide] = useState<"FRONT" | "BACK">("FRONT");
  const [selectedFieldIdx, setSelectedFieldIdx] = useState<number>(0);
  const [qrSampleUrl, setQrSampleUrl] = useState<string | null>(null);
  const [newFieldToAdd, setNewFieldToAdd] = useState<string>("work_type");
  const [newTplOpen, setNewTplOpen] = useState(false);
  const [newTplKey, setNewTplKey] = useState("");
  const [newTplTitle, setNewTplTitle] = useState("");
  const [newTplCategory, setNewTplCategory] = useState("");
  const [a4PreviewOpen, setA4PreviewOpen] = useState(false);
  const [a4FrontUrl, setA4FrontUrl] = useState<string | null>(null);
  const [a4BackUrl, setA4BackUrl] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const previewCanvasRef = useRef<HTMLCanvasElement | null>(null);

  const isMasterAdmin = me.role === "MASTER_ADMIN";

  const loadTemplates = useCallback(async () => {
    try {
      const rows = await listPassCardTemplates(true, token);
      setTemplates(rows);
      setSelectedKey((prev) =>
        prev && rows.some((r) => r.template_key === prev)
          ? prev
          : rows[0]?.template_key ?? ""
      );
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to load Pass Card templates"));
    }
  }, [token]);

  useEffect(() => {
    void loadTemplates();
  }, [loadTemplates]);

  useEffect(() => {
    void QRCode.toDataURL("AFS-SULUR-SAMPLE-PASS", {
      width: 120,
      margin: 1,
    })
      .then(setQrSampleUrl)
      .catch(() => {
        // Ignore in headless tests without canvas
      });
  }, []);

  const currentTpl = useMemo(
    () => templates.find((t) => t.template_key === selectedKey) ?? null,
    [templates, selectedKey]
  );

  useEffect(() => {
    if (!currentTpl) return;
    setDraftTitle(currentTpl.title);
    setDraftDescription(currentTpl.description ?? "");
    setDraftLayout(structuredClone(currentTpl.layout_config));
    setSelectedFieldIdx(0);
  }, [currentTpl]);

  useEffect(() => {
    if (!previewCanvasRef.current || !draftLayout) return;
    const selectedField = draftLayout.fields[selectedFieldIdx];
    void renderPassCardCanvas(previewCanvasRef.current, {
      layout: draftLayout,
      side: activeSide,
      data: SAMPLE_PASS_CARD_DATA,
      qrDataUrl: qrSampleUrl,
      selectedFieldKey:
        selectedField && selectedField.side === activeSide
          ? selectedField.field_key
          : null,
    });
  }, [draftLayout, activeSide, selectedFieldIdx, qrSampleUrl]);

  const sideFields = useMemo(() => {
    if (!draftLayout) return [];
    return draftLayout.fields
      .map((field, index) => ({ field, index }))
      .filter(({ field }) => field.side === activeSide);
  }, [draftLayout, activeSide]);

  const activeField =
    draftLayout && draftLayout.fields[selectedFieldIdx]
      ? draftLayout.fields[selectedFieldIdx]
      : null;

  if (!isMasterAdmin) {
    return (
      <Banner
        status="warning"
        collapsible={false}
        title="Master Admin Access Required"
        description="Pass Card Builder Studio is restricted strictly to MASTER_ADMIN accounts."
      />
    );
  }

  function updateFieldAt(
    idx: number,
    patch: Partial<PassCardFieldPlacement>
  ) {
    setDraftLayout((prev) => {
      if (!prev) return prev;
      const nextFields = prev.fields.map((f, i) =>
        i === idx ? { ...f, ...patch } : f
      );
      return { ...prev, fields: nextFields };
    });
  }

  function handleMoveField(idx: number, delta: -1 | 1) {
    setDraftLayout((prev) => {
      if (!prev) return prev;
      const target = idx + delta;
      if (target < 0 || target >= prev.fields.length) return prev;
      const copy = [...prev.fields];
      const [moved] = copy.splice(idx, 1);
      if (!moved) return prev;
      copy.splice(target, 0, moved);
      return { ...prev, fields: copy };
    });
    setSelectedFieldIdx((prev) => Math.max(0, prev + delta));
  }

  function handleAddField() {
    if (!draftLayout) return;
    const meta = AVAILABLE_STUDIO_FIELDS.find((f) => f.key === newFieldToAdd);
    if (!meta) return;
    const nextPlacement: PassCardFieldPlacement = {
      field_key: meta.key,
      label: meta.label,
      side: activeSide,
      x_pct: 6,
      y_pct: 75,
      width_pct: meta.key === "photo" || meta.key === "qr_code" ? 20 : null,
      height_pct: meta.key === "photo" ? 42 : meta.key === "qr_code" ? 34 : null,
      font_size_px: 10,
      font_weight: "600",
      color: "#0f172a",
      text_align: "left",
      show_label: meta.key !== "qr_code" && meta.key !== "photo",
      is_visible: true,
    };
    const nextIdx = draftLayout.fields.length;
    setDraftLayout((prev) =>
      prev ? { ...prev, fields: [...prev.fields, nextPlacement] } : prev
    );
    setSelectedFieldIdx(nextIdx);
  }

  function handleRemoveField(idx: number) {
    setDraftLayout((prev) => {
      if (!prev) return prev;
      return {
        ...prev,
        fields: prev.fields.filter((_, i) => i !== idx),
      };
    });
    setSelectedFieldIdx(0);
  }

  function handleCanvasClick(event: React.MouseEvent<HTMLCanvasElement>) {
    if (!previewCanvasRef.current || !activeField) return;
    if (activeField.side !== activeSide) return;
    const rect = previewCanvasRef.current.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const xPct = Math.round(((event.clientX - rect.left) / rect.width) * 100);
    const yPct = Math.round(((event.clientY - rect.top) / rect.height) * 100);
    updateFieldAt(selectedFieldIdx, {
      x_pct: Math.min(95, Math.max(2, xPct)),
      y_pct: Math.min(94, Math.max(18, yPct)),
    });
  }

  async function handleUploadBg(side: "FRONT" | "BACK", file: File | null) {
    if (!file || !draftLayout) return;
    const b64 = await fileToBase64(file);
    const dataUrl = `data:${file.type || "image/png"};base64,${b64}`;
    setDraftLayout((prev) =>
      prev
        ? {
            ...prev,
            ...(side === "FRONT"
              ? { front_bg_image_b64: dataUrl }
              : { back_bg_image_b64: dataUrl }),
          }
        : prev
    );
  }

  async function handleSaveTemplate() {
    if (!currentTpl || !draftLayout) return;
    setBusy(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const updated = await updatePassCardTemplate(
        currentTpl.template_key,
        {
          title: draftTitle.trim() || currentTpl.title,
          description: draftDescription.trim() || null,
          layout_config: draftLayout,
        },
        token
      );
      setStatusMsg(
        `Saved "${updated.title}" (v${updated.version_no}) cleanly for pass card printing.`
      );
      await loadTemplates();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to save pass card template"));
    } finally {
      setBusy(false);
    }
  }

  async function handleResetTemplate() {
    if (!currentTpl) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const reset = await resetPassCardTemplate(currentTpl.template_key, token);
      setStatusMsg(`Restored default station layout for ${reset.title}.`);
      await loadTemplates();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to reset template"));
    } finally {
      setBusy(false);
    }
  }

  async function handleDeleteCustomTemplate() {
    if (!currentTpl || currentTpl.is_builtin_default) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      await deletePassCardTemplate(currentTpl.template_key, token);
      setStatusMsg(`Deleted custom template ${currentTpl.title}.`);
      setSelectedKey("");
      await loadTemplates();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to delete template"));
    } finally {
      setBusy(false);
    }
  }

  async function handleCreateNewTemplate() {
    if (!draftLayout || !newTplKey.trim() || !newTplTitle.trim()) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const created = await createPassCardTemplate(
        {
          template_key: newTplKey.trim(),
          title: newTplTitle.trim(),
          target_category: newTplCategory.trim() || null,
          description: "Custom Pass Card Studio layout",
          layout_config: draftLayout,
        },
        token
      );
      setNewTplOpen(false);
      setNewTplKey("");
      setNewTplTitle("");
      setNewTplCategory("");
      setSelectedKey(created.template_key);
      setStatusMsg(`Created new Pass Card template "${created.title}".`);
      await loadTemplates();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to create template"));
    } finally {
      setBusy(false);
    }
  }

  async function handleOpenA4Preview() {
    if (!draftLayout) return;
    const fCanvas = document.createElement("canvas");
    const bCanvas = document.createElement("canvas");
    await renderPassCardCanvas(fCanvas, {
      layout: draftLayout,
      side: "FRONT",
      data: SAMPLE_PASS_CARD_DATA,
      qrDataUrl: qrSampleUrl,
      scalePxPerMm: 8,
    });
    await renderPassCardCanvas(bCanvas, {
      layout: draftLayout,
      side: "BACK",
      data: SAMPLE_PASS_CARD_DATA,
      qrDataUrl: qrSampleUrl,
      scalePxPerMm: 8,
    });
    try {
      setA4FrontUrl(fCanvas.toDataURL("image/png"));
      setA4BackUrl(bCanvas.toDataURL("image/png"));
    } catch {
      setA4FrontUrl(null);
      setA4BackUrl(null);
    }
    setA4PreviewOpen(true);
  }

  return (
    <VStack gap={4}>
      <Card padding={4}>
        <VStack gap={3}>
          <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
            <HStack gap={2} vAlign="center">
              <IdBadgeIcon width={20} height={20} />
              <VStack gap={0.5}>
                <Heading level={2}>
                  Pass Card Builder Studio (Super Admin Only)
                </Heading>
                <Text type="supporting" color="secondary">
                  Design &amp; rearrange Front/Back pass card fields, colors, watermark backgrounds, and A4 multi-card print sheets per station pass category.
                </Text>
              </VStack>
            </HStack>
            <HStack gap={2} wrap="wrap">
              <Button
                variant="secondary"
                label="+ New Custom Card Template"
                onClick={() => setNewTplOpen(true)}
              />
              <Button
                variant="secondary"
                icon={<PrinterIcon width={14} height={14} />}
                label="A4 Print Sheet Preview"
                onClick={() => void handleOpenA4Preview()}
                isDisabled={!draftLayout}
              />
              <Button
                variant="primary"
                label={busy ? "Saving..." : "Save Pass Card Layout"}
                isLoading={busy}
                isDisabled={!draftLayout || busy}
                onClick={() => void handleSaveTemplate()}
              />
            </HStack>
          </HStack>

          <FeedbackBanner
            statusMsg={statusMsg}
            errorMsg={errorMsg}
            onDismissStatus={() => setStatusMsg(null)}
            onDismissError={() => setErrorMsg(null)}
          />

          <HStack gap={3} wrap="wrap" vAlign="end">
            <Selector
              label="Select Pass Card Template"
              value={selectedKey || undefined}
              onChange={(v) => v && setSelectedKey(v)}
              options={templates.map((t) => ({
                value: t.template_key,
                label: `${t.title}${t.target_category ? ` (${humanCategoryLabel(t.target_category)})` : ""}`,
              }))}
              width={360}
            />
            {currentTpl && (
              <HStack gap={1.5} vAlign="center">
                <Badge
                  variant={currentTpl.is_builtin_default ? "blue" : "purple"}
                  label={
                    currentTpl.is_builtin_default
                      ? `Built-in Default · v${currentTpl.version_no}`
                      : `Custom Studio · v${currentTpl.version_no}`
                  }
                />
                {currentTpl.is_builtin_default ? (
                  <Button
                    size="sm"
                    variant="secondary"
                    label="Reset Default"
                    onClick={() => void handleResetTemplate()}
                    isDisabled={busy}
                  />
                ) : (
                  <Button
                    size="sm"
                    variant="destructive"
                    label="Delete Template"
                    onClick={() => void handleDeleteCustomTemplate()}
                    isDisabled={busy}
                  />
                )}
              </HStack>
            )}
          </HStack>
        </VStack>
      </Card>

      {draftLayout && (
        <Grid columns={{ minWidth: 340, max: 2 }} gap={4}>
          <Card padding={4}>
            <VStack gap={3}>
              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                <Heading level={3}>Live Card Canvas Preview</Heading>
                <SegmentedControl
                  label="Card Side"
                  size="sm"
                  value={activeSide}
                  onChange={(v) => setActiveSide(v as "FRONT" | "BACK")}
                >
                  <SegmentedControlItem value="FRONT" label="Front Side" />
                  <SegmentedControlItem value="BACK" label="Back Side" />
                </SegmentedControl>
              </HStack>

              <Text size="sm" color="secondary">
                Select any field in the right panel, then click anywhere on the card preview below to reposition it cleanly.
              </Text>

              <div style={{ display: "flex", justifyContent: "center" }}>
                <canvas
                  ref={previewCanvasRef}
                  data-testid="pass-studio-canvas"
                  onClick={handleCanvasClick}
                  style={{
                    maxWidth: "100%",
                    height: "auto",
                    cursor: "crosshair",
                    borderRadius: 8,
                    boxShadow: "0 4px 16px rgba(15, 23, 42, 0.12)",
                  }}
                />
              </div>

              <Divider />

              <Grid columns={{ minWidth: 160, max: 2 }} gap={2}>
                <TextInput
                  label="Template Title"
                  value={draftTitle}
                  onChange={setDraftTitle}
                />
                <TextInput
                  label="Header Banner Title"
                  value={draftLayout.header_title}
                  onChange={(v) =>
                    setDraftLayout((p) => (p ? { ...p, header_title: v } : p))
                  }
                />
                <NumberInput
                  label="Card Width (mm)"
                  value={draftLayout.card_width_mm}
                  min={45}
                  max={210}
                  step={0.5}
                  onChange={(v) =>
                    setDraftLayout((p) =>
                      p && typeof v === "number" ? { ...p, card_width_mm: v } : p
                    )
                  }
                />
                <NumberInput
                  label="Card Height (mm)"
                  value={draftLayout.card_height_mm}
                  min={35}
                  max={210}
                  step={0.5}
                  onChange={(v) =>
                    setDraftLayout((p) =>
                      p && typeof v === "number" ? { ...p, card_height_mm: v } : p
                    )
                  }
                />
                <TextInput
                  label="Front Background Hex"
                  value={draftLayout.front_bg_color}
                  onChange={(v) =>
                    setDraftLayout((p) => (p ? { ...p, front_bg_color: v } : p))
                  }
                />
                <TextInput
                  label="Front Accent Hex"
                  value={draftLayout.front_accent_color}
                  onChange={(v) =>
                    setDraftLayout((p) =>
                      p ? { ...p, front_accent_color: v } : p
                    )
                  }
                />
                <TextInput
                  label="Back Background Hex"
                  value={draftLayout.back_bg_color}
                  onChange={(v) =>
                    setDraftLayout((p) => (p ? { ...p, back_bg_color: v } : p))
                  }
                />
                <TextInput
                  label="Back Accent Hex"
                  value={draftLayout.back_accent_color}
                  onChange={(v) =>
                    setDraftLayout((p) =>
                      p ? { ...p, back_accent_color: v } : p
                    )
                  }
                />
              </Grid>

              <HStack gap={2} wrap="wrap">
                <label>
                  <Text size="sm" weight="semibold">
                    Upload {activeSide} Watermark / Logo Image
                  </Text>
                  <input
                    type="file"
                    accept="image/png,image/jpeg,image/webp"
                    onChange={(e) => {
                      const f = e.target.files?.[0] ?? null;
                      void handleUploadBg(activeSide, f);
                    }}
                  />
                </label>
                <Button
                  size="sm"
                  variant="ghost"
                  label={`Clear ${activeSide} Bg Image`}
                  onClick={() =>
                    setDraftLayout((p) =>
                      p
                        ? {
                            ...p,
                            ...(activeSide === "FRONT"
                              ? { front_bg_image_b64: null }
                              : { back_bg_image_b64: null }),
                          }
                        : p
                    )
                  }
                />
              </HStack>

              {activeSide === "BACK" && (
                <TextArea
                  label="Back Side Terms & Instructions (One per line)"
                  value={draftLayout.back_terms.join("\n")}
                  onChange={(v) =>
                    setDraftLayout((p) =>
                      p
                        ? {
                            ...p,
                            back_terms: v
                              .split(/\r?\n/)
                              .map((s) => s.trim())
                              .filter(Boolean)
                              .slice(0, 12),
                          }
                        : p
                    )
                  }
                />
              )}
            </VStack>
          </Card>

          <Card padding={4}>
            <VStack gap={3}>
              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                <Heading level={3}>
                  {activeSide} Card Fields ({sideFields.length})
                </Heading>
                <HStack gap={1.5} vAlign="end">
                  <Selector
                    label="Add Pass Field"
                    size="sm"
                    value={newFieldToAdd}
                    onChange={(v) => v && setNewFieldToAdd(v)}
                    options={AVAILABLE_STUDIO_FIELDS.map((f) => ({
                      value: f.key,
                      label: f.label,
                    }))}
                  />
                  <Button
                    size="sm"
                    variant="secondary"
                    label="+ Add Field"
                    onClick={handleAddField}
                  />
                </HStack>
              </HStack>

              <VStack gap={1.5}>
                {sideFields.map(({ field, index }) => {
                  const isSelected = index === selectedFieldIdx;
                  return (
                    <Card
                      key={`${field.side}-${field.field_key}-${index}`}
                      padding={2}
                      variant={isSelected ? "blue" : "default"}
                    >
                      <HStack hAlign="between" vAlign="center" gap={2}>
                        <VStack gap={0.5}>
                          <Text weight="semibold" size="sm">
                            {field.label} ({field.field_key})
                          </Text>
                          <Text size="sm" color="secondary">
                            X: {field.x_pct}% · Y: {field.y_pct}% · {field.font_size_px}px{" "}
                            {field.is_visible ? "" : "· Hidden"}
                          </Text>
                        </VStack>
                        <HStack gap={1}>
                          <Button
                            size="sm"
                            variant={isSelected ? "primary" : "ghost"}
                            label="Edit"
                            onClick={() => setSelectedFieldIdx(index)}
                          />
                          <Button
                            size="sm"
                            variant="ghost"
                            label="Up"
                            onClick={() => handleMoveField(index, -1)}
                            isDisabled={index === 0}
                          />
                          <Button
                            size="sm"
                            variant="ghost"
                            label="Down"
                            onClick={() => handleMoveField(index, 1)}
                            isDisabled={index === draftLayout.fields.length - 1}
                          />
                          <Button
                            size="sm"
                            variant="destructive"
                            label="Remove"
                            onClick={() => handleRemoveField(index)}
                          />
                        </HStack>
                      </HStack>
                    </Card>
                  );
                })}
              </VStack>

              {activeField && (
                <>
                  <Divider />
                  <Heading level={4}>
                    Selected Element: {activeField.label}
                  </Heading>
                  <Grid columns={{ minWidth: 140, max: 3 }} gap={2}>
                    <TextInput
                      label="Printed Label"
                      value={activeField.label}
                      onChange={(v) =>
                        updateFieldAt(selectedFieldIdx, { label: v })
                      }
                    />
                    <NumberInput
                      label="X Position (%)"
                      value={activeField.x_pct}
                      min={0}
                      max={95}
                      onChange={(v) =>
                        typeof v === "number" &&
                        updateFieldAt(selectedFieldIdx, { x_pct: v })
                      }
                    />
                    <NumberInput
                      label="Y Position (%)"
                      value={activeField.y_pct}
                      min={0}
                      max={95}
                      onChange={(v) =>
                        typeof v === "number" &&
                        updateFieldAt(selectedFieldIdx, { y_pct: v })
                      }
                    />
                    <NumberInput
                      label="Font Size (px)"
                      value={activeField.font_size_px}
                      min={6}
                      max={36}
                      onChange={(v) =>
                        typeof v === "number" &&
                        updateFieldAt(selectedFieldIdx, { font_size_px: v })
                      }
                    />
                    <TextInput
                      label="Text Color Hex"
                      value={activeField.color}
                      onChange={(v) =>
                        updateFieldAt(selectedFieldIdx, { color: v })
                      }
                    />
                    <Selector
                      label="Font Weight"
                      value={activeField.font_weight}
                      onChange={(v) =>
                        v &&
                        updateFieldAt(selectedFieldIdx, {
                          font_weight: v as "400" | "600" | "700" | "800",
                        })
                      }
                      options={[
                        { value: "400", label: "Regular (400)" },
                        { value: "600", label: "SemiBold (600)" },
                        { value: "700", label: "Bold (700)" },
                        { value: "800", label: "ExtraBold (800)" },
                      ]}
                    />
                  </Grid>
                  <HStack gap={3}>
                    <CheckboxInput
                      label="Visible on Card"
                      value={activeField.is_visible}
                      onChange={(v) =>
                        updateFieldAt(selectedFieldIdx, { is_visible: v })
                      }
                    />
                    <CheckboxInput
                      label="Show Field Label Prefix"
                      value={activeField.show_label}
                      onChange={(v) =>
                        updateFieldAt(selectedFieldIdx, { show_label: v })
                      }
                    />
                  </HStack>
                </>
              )}
            </VStack>
          </Card>
        </Grid>
      )}

      <Dialog
        isOpen={newTplOpen}
        onOpenChange={setNewTplOpen}
        width={460}
      >
        <Layout
          header={
            <DialogHeader
              hasDivider
              title="Create Custom Pass Card Template"
              onOpenChange={setNewTplOpen}
            />
          }
          content={
            <LayoutContent>
              <VStack gap={3}>
                <TextInput
                  label="Template Key"
                  placeholder="e.g., SULUR_VIP_GUEST_2027"
                  value={newTplKey}
                  onChange={setNewTplKey}
                  isRequired
                />
                <TextInput
                  label="Template Display Name"
                  placeholder="e.g., Station VIP Pass Layout"
                  value={newTplTitle}
                  onChange={setNewTplTitle}
                  isRequired
                />
                <TextInput
                  label="Target Station Category (Optional)"
                  placeholder="e.g., DOMESTIC_SERVANT or leave blank"
                  value={newTplCategory}
                  onChange={setNewTplCategory}
                  isOptional
                />
              </VStack>
            </LayoutContent>
          }
          footer={
            <LayoutFooter hasDivider>
              <HStack hAlign="end" gap={2} width="100%">
                <Button
                  variant="ghost"
                  label="Cancel"
                  onClick={() => setNewTplOpen(false)}
                />
                <Button
                  variant="primary"
                  label="Create Template"
                  isDisabled={!newTplKey.trim() || !newTplTitle.trim() || busy}
                  onClick={() => void handleCreateNewTemplate()}
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>

      <Dialog
        isOpen={a4PreviewOpen}
        onOpenChange={setA4PreviewOpen}
        width={760}
      >
        <Layout
          header={
            <DialogHeader
              hasDivider
              title="A4 Multi-Card Sheet Preview (Front & Back)"
              onOpenChange={setA4PreviewOpen}
            />
          }
          content={
            <LayoutContent>
              <VStack gap={3}>
                <Text size="sm" color="secondary">
                  Previewing sample pass sheet ready for offline station duplex printing:
                </Text>
                <div className="afs-printable-pass-root">
                  <Grid columns={{ minWidth: 260, max: 2 }} gap={3}>
                    {a4FrontUrl && (
                      <img
                        src={a4FrontUrl}
                        alt="Sample Front Pass Card"
                        style={{ width: "100%", height: "auto", borderRadius: 6 }}
                      />
                    )}
                    {a4BackUrl && (
                      <img
                        src={a4BackUrl}
                        alt="Sample Back Pass Card"
                        style={{ width: "100%", height: "auto", borderRadius: 6 }}
                      />
                    )}
                  </Grid>
                </div>
              </VStack>
            </LayoutContent>
          }
          footer={
            <LayoutFooter hasDivider>
              <HStack hAlign="between" width="100%" vAlign="center" wrap="wrap" gap={2}>
                <Button
                  variant="ghost"
                  label="Close"
                  onClick={() => setA4PreviewOpen(false)}
                />
                <DirectPrintActions
                  token={token}
                  jobTitle={`PassStudio-${selectedKey || "A4Sheet"}`}
                  browserPrintLabel="Print A4 Sheet"
                  renderPngBase64={async () =>
                    await combineDataUrlsToA4PngBase64([a4FrontUrl, a4BackUrl])
                  }
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>
    </VStack>
  );
}
