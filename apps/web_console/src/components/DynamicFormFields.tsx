import { useEffect, useRef, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { DateInput } from "@astryxdesign/core/DateInput";
import { DateTimeInput, type ISODateTimeString } from "@astryxdesign/core/DateTimeInput";
import type { ISOTimeString } from "@astryxdesign/core/utils";
import { Divider } from "@astryxdesign/core/Divider";
import { Field } from "@astryxdesign/core/Field";
import { FileInput } from "@astryxdesign/core/FileInput";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { IconButton } from "@astryxdesign/core/IconButton";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { Popover } from "@astryxdesign/core/Popover";
import { Selector } from "@astryxdesign/core/Selector";
import { Switch } from "@astryxdesign/core/Switch";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { Time24Input } from "./Time24Input";
import { apiRequest } from "../api/client";
import type {
  FormAttachmentSummaryResponse,
  FormFieldConfig,
  FormFieldInputType,
  FormTargetScope,
  FormTemplateSchemaPayload,
} from "../api/types";
import {
  DB_ENUM_LOCKED_DROPDOWN_KEYS,
  FIELD_TYPE_OPTIONS,
  getBuiltinFieldConfig,
  getOrderedSections,
  getVisibleFieldsBySection,
  readFileAsBase64,
  STRUCTURAL_BUILTIN_FIELD_KEYS,
  validateCustomFieldEntry,
} from "../utils/formTemplates";
import { toIsoDateString, toIsoTimeString } from "../utils/humanLabels";
import {
  base64ToDataUrl,
  useEdgeScannerPrinter,
} from "../hooks/useEdgeScannerPrinter";
import { formatOperatorError } from "./FeedbackBanner";
import { CameraIcon, InfoIcon, PlusIcon, ScannerIcon, TrashIcon } from "./Icons";

const ACCEPTED_MEDIA_TYPES = new Set([
  "application/pdf",
  "image/png",
  "image/jpeg",
  "image/webp",
]);

interface StoredAttachmentMeta {
  attachment_id: string;
  filename: string;
  mime_type: string;
  capture_source: "FILE_UPLOAD" | "CAMERA_CAPTURE";
  byte_size?: number;
  preview_data_url?: string;
}

function toBrandedTime(raw: unknown): ISOTimeString | undefined {
  if (typeof raw !== "string") return undefined;
  const trimmed = raw.trim();
  if (!/^\d{2}:\d{2}(:\d{2})?$/.test(trimmed)) return undefined;
  return trimmed.slice(0, 5) as ISOTimeString;
}

function toBrandedDateTime(raw: unknown): ISODateTimeString | undefined {
  if (typeof raw !== "string") return undefined;
  const trimmed = raw.trim().replace(" ", "T");
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(trimmed)) return undefined;
  return trimmed.slice(0, 16) as ISODateTimeString;
}

function asAttachmentMeta(raw: unknown): StoredAttachmentMeta | null {
  if (!raw || typeof raw !== "object") return null;
  const obj = raw as Record<string, unknown>;
  if (typeof obj.attachment_id === "string" && typeof obj.filename === "string") {
    return {
      attachment_id: obj.attachment_id,
      filename: obj.filename,
      mime_type: typeof obj.mime_type === "string" ? obj.mime_type : "application/octet-stream",
      capture_source:
        obj.capture_source === "CAMERA_CAPTURE" ? "CAMERA_CAPTURE" : "FILE_UPLOAD",
      byte_size: typeof obj.byte_size === "number" ? obj.byte_size : undefined,
      preview_data_url:
        typeof obj.preview_data_url === "string" ? obj.preview_data_url : undefined,
    };
  }
  return null;
}

interface DynamicFieldControlProps {
  field: FormFieldConfig;
  value: unknown;
  onChange: (nextVal: unknown) => void;
  token: string;
  targetScope: FormTargetScope;
  isPreviewOnly?: boolean;
}

export interface SchemaAdaptableFieldProps {
  schema: FormTemplateSchemaPayload | null | undefined;
  fieldKey: string;
  fallbackLabel: string;
  fallbackPlaceholder?: string;
  fallbackDescription?: string;
  fallbackRequired?: boolean;
  value: string;
  onChange: (next: string) => void;
  disabled?: boolean;
  width?: string | number;
}

/**
 * Renders any customizable built-in scalar field according to the active Form Builder schema.
 * Supports switching TEXT -> DROPDOWN (with preset/custom options), NUMBER_INT, DATE, TIME (24H), etc.
 */
export function SchemaAdaptableField({
  schema,
  fieldKey,
  fallbackLabel,
  fallbackPlaceholder,
  fallbackDescription,
  fallbackRequired = false,
  value,
  onChange,
  disabled = false,
  width = "100%",
}: SchemaAdaptableFieldProps) {
  const cfg = getBuiltinFieldConfig(schema, fieldKey);
  if (cfg && !cfg.is_visible) {
    return null;
  }
  const label = cfg?.label ?? fallbackLabel;
  const placeholder = cfg?.placeholder ?? fallbackPlaceholder;
  const description = cfg?.help_text ?? fallbackDescription;
  const isReq = cfg ? cfg.is_required : fallbackRequired;
  const ftype = cfg?.field_type ?? "TEXT";

  if (ftype === "DROPDOWN" && cfg && cfg.options.length > 0) {
    const baseOptions = cfg.options.map((opt) => ({
      value: opt.value,
      label: opt.label,
    }));
    const hasCurrent = !value || baseOptions.some((o) => o.value === value);
    const options = hasCurrent
      ? baseOptions
      : [{ value, label: `${value} (Saved)` }, ...baseOptions];
    const effectiveOptions = isReq
      ? options
      : [{ value: "", label: `— Select ${label} —` }, ...options];

    return (
      <Selector
        placement="below"
        label={label}
        description={description}
        placeholder={placeholder ?? `Select ${label}...`}
        value={value}
        options={effectiveOptions}
        onChange={onChange}
        isRequired={isReq}
        isOptional={!isReq}
        isDisabled={disabled}
        width={width}
      />
    );
  }

  if (ftype === "NUMBER_INT" || ftype === "NUMBER_DECIMAL") {
    const numParsed = value.trim() === "" ? undefined : Number(value);
    const safeNum =
      numParsed !== undefined && !Number.isNaN(numParsed) ? numParsed : undefined;
    return (
      <NumberInput
        label={label}
        description={description}
        placeholder={placeholder ?? (ftype === "NUMBER_INT" ? "Enter number..." : "0.00")}
        value={safeNum}
        onChange={(nextNum) =>
          onChange(nextNum === undefined || nextNum === null ? "" : String(nextNum))
        }
        isIntegerOnly={ftype === "NUMBER_INT"}
        min={cfg?.min_value ?? undefined}
        max={cfg?.max_value ?? undefined}
        isRequired={isReq}
        isOptional={!isReq}
        isDisabled={disabled}
        width={width}
      />
    );
  }

  if (ftype === "DATE") {
    return (
      <DateInput
        label={label}
        description={description}
        format="system_date"
        presentation="native"
        value={value ? toIsoDateString(value) : undefined}
        onChange={(v) => onChange(v ?? "")}
        isRequired={isReq}
        isOptional={!isReq}
        isDisabled={disabled}
      />
    );
  }

  if (ftype === "TIME") {
    return (
      <Time24Input
        label={label}
        description={description}
        value={value ? toIsoTimeString(value) : undefined}
        onChange={(v) => onChange(v ?? "")}
        isRequired={isReq}
        isOptional={!isReq}
        isDisabled={disabled}
      />
    );
  }

  if (ftype === "DATETIME") {
    return (
      <DateTimeInput
        label={label}
        description={description}
        hourFormat="24h"
        presentation="native"
        value={toBrandedDateTime(value)}
        onChange={(v) => onChange(v ?? "")}
        isRequired={isReq}
        isOptional={!isReq}
        isDisabled={disabled}
      />
    );
  }

  return (
    <TextInput
      label={label}
      type={ftype === "PHONE" ? "tel" : "text"}
      placeholder={placeholder}
      description={description}
      value={value}
      onChange={(next) =>
        onChange(cfg?.max_length ? next.slice(0, cfg.max_length) : next)
      }
      isRequired={isReq}
      isOptional={!isReq}
      isDisabled={disabled}
      width={width}
    />
  );
}

export function DynamicFieldControl({
  field,
  value,
  onChange,
  token,
  targetScope,
  isPreviewOnly = false,
}: DynamicFieldControlProps) {
  const [uploadBusy, setUploadBusy] = useState(false);
  const [mediaError, setMediaError] = useState<string | null>(null);
  const [selectedFile, setSelectedFile] = useState<File | File[] | null>(null);
  const [cameraOpen, setCameraOpen] = useState(false);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const isMediaField =
    field.field_type === "FILE_UPLOAD" || field.field_type === "CAMERA_CAPTURE";
  const {
    hasReadyScanner,
    scanners,
    scanningFromPrinter,
    scanFromPrinter,
  } = useEdgeScannerPrinter(token, isMediaField && !isPreviewOnly);

  useEffect(() => {
    return () => {
      streamRef.current?.getTracks().forEach((track) => track.stop());
    };
  }, []);

  function stopCamera() {
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    if (videoRef.current) {
      videoRef.current.srcObject = null;
    }
    setCameraOpen(false);
  }

  async function uploadEncryptedAttachment(opts: {
    filename: string;
    mimeType: string;
    b64: string;
    dataUrl?: string;
    captureSource: "FILE_UPLOAD" | "CAMERA_CAPTURE";
  }) {
    setMediaError(null);
    if (isPreviewOnly) {
      onChange({
        attachment_id: `preview-${field.field_key}`,
        filename: opts.filename,
        mime_type: opts.mimeType,
        capture_source: opts.captureSource,
        preview_data_url: opts.dataUrl,
      } satisfies StoredAttachmentMeta);
      return;
    }
    setUploadBusy(true);
    try {
      const resp = await apiRequest<FormAttachmentSummaryResponse>(
        "/api/v1/forms/attachments",
        {
          method: "POST",
          token,
          body: {
            target_scope: targetScope,
            field_key: field.field_key,
            capture_source: opts.captureSource,
            original_filename: opts.filename,
            mime_type: opts.mimeType,
            content_b64: opts.b64,
          },
        }
      );
      onChange({
        attachment_id: resp.id,
        filename: resp.original_filename,
        mime_type: resp.mime_type,
        capture_source: resp.capture_source,
        byte_size: resp.byte_size,
        preview_data_url: opts.mimeType.startsWith("image/") ? opts.dataUrl : undefined,
      } satisfies StoredAttachmentMeta);
    } catch (err) {
      setMediaError(formatOperatorError(err, "Encrypted attachment upload failed"));
    } finally {
      setUploadBusy(false);
    }
  }

  async function handleFilePicked(next: File | File[] | null) {
    setSelectedFile(next);
    setMediaError(null);
    const file = Array.isArray(next) ? next[0] : next;
    if (!file) {
      onChange(null);
      return;
    }
    if (!ACCEPTED_MEDIA_TYPES.has(file.type)) {
      setMediaError("Supported formats: PDF, PNG, JPG, or WEBP (max 5 MB).");
      return;
    }
    if (file.size > 5_242_880) {
      setMediaError("Selected file exceeds 5 MB limit.");
      return;
    }
    try {
      const { b64, dataUrl } = await readFileAsBase64(file);
      await uploadEncryptedAttachment({
        filename: file.name,
        mimeType: file.type,
        b64,
        dataUrl,
        captureSource: "FILE_UPLOAD",
      });
    } catch (err) {
      setMediaError(formatOperatorError(err, "Failed to read file"));
    }
  }

  async function handleOpenCamera() {
    setMediaError(null);
    if (!navigator.mediaDevices?.getUserMedia) {
      setMediaError(
        "Webcam API is unavailable in this browser context. Use a local USB camera over HTTPS/localhost."
      );
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ video: true });
      streamRef.current = stream;
      setCameraOpen(true);
      window.setTimeout(() => {
        if (videoRef.current) {
          videoRef.current.srcObject = stream;
          void videoRef.current.play();
        }
      }, 60);
    } catch {
      setMediaError("Camera permission denied or camera device is busy.");
    }
  }

  async function handleCapturePhoto() {
    const video = videoRef.current;
    if (!video) return;
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth || 960;
    canvas.height = video.videoHeight || 720;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    const dataUrl = canvas.toDataURL("image/jpeg", 0.88);
    const b64 = dataUrl.split(",", 2)[1] ?? "";
    stopCamera();
    await uploadEncryptedAttachment({
      filename: `${field.field_key}_${Date.now()}.jpg`,
      mimeType: "image/jpeg",
      b64,
      dataUrl,
      captureSource: "CAMERA_CAPTURE",
    });
  }

  async function handleScanViaUsbPrinter(
    captureSource: "FILE_UPLOAD" | "CAMERA_CAPTURE"
  ) {
    setMediaError(null);
    try {
      const scan = await scanFromPrinter({
        dpi: 200,
        color_mode: "COLOR",
        output_format: "JPEG",
      });
      await uploadEncryptedAttachment({
        filename: scan.filename,
        mimeType: scan.mime_type,
        b64: scan.content_b64,
        dataUrl: base64ToDataUrl(scan.content_b64, scan.mime_type),
        captureSource,
      });
    } catch (err) {
      setMediaError(
        formatOperatorError(err, "Unable to scan from workstation USB printer")
      );
    }
  }

  const validationErr =
    field.source === "CUSTOM" ? validateCustomFieldEntry(field, value) : null;
  const activeErr = mediaError ?? (value !== undefined && value !== "" ? validationErr : null);
  const statusProp = activeErr
    ? ({ type: "error", message: activeErr } as const)
    : undefined;

  if (field.field_type === "BOOLEAN") {
    return (
      <Switch
        label={field.label}
        description={field.help_text ?? undefined}
        value={Boolean(value)}
        onChange={(chk) => onChange(chk)}
      />
    );
  }

  if (field.field_type === "NUMBER_INT" || field.field_type === "NUMBER_DECIMAL") {
    return (
      <NumberInput
        label={field.label}
        description={field.help_text ?? undefined}
        placeholder={field.placeholder ?? undefined}
        value={typeof value === "number" ? value : null}
        onChange={(num) => onChange(num)}
        isIntegerOnly={field.field_type === "NUMBER_INT"}
        min={field.min_value}
        max={field.max_value}
        isRequired={field.is_required}
        isOptional={!field.is_required}
        status={statusProp}
      />
    );
  }

  if (field.field_type === "DATE") {
    const strVal = typeof value === "string" && value ? value : undefined;
    return (
      <DateInput
        label={field.label}
        description={field.help_text ?? undefined}
        value={strVal ? toIsoDateString(strVal) : undefined}
        onChange={(d) => onChange(d ?? "")}
        format="system_date"
        presentation="native"
        hasClear={!field.is_required}
        isRequired={field.is_required}
        isOptional={!field.is_required}
        status={statusProp}
      />
    );
  }

  if (field.field_type === "TIME") {
    return (
      <Time24Input
        label={field.label}
        description={field.help_text ?? undefined}
        value={toBrandedTime(value)}
        onChange={(t) => onChange(t ?? "")}
        hasClear={!field.is_required}
        isRequired={field.is_required}
        isOptional={!field.is_required}
        status={statusProp}
      />
    );
  }

  if (field.field_type === "DATETIME") {
    return (
      <DateTimeInput
        label={field.label}
        description={field.help_text ?? undefined}
        value={toBrandedDateTime(value)}
        onChange={(dt) => onChange(dt ?? "")}
        hourFormat="24h"
        presentation="native"
        hasClear={!field.is_required}
        isRequired={field.is_required}
        isOptional={!field.is_required}
        status={statusProp}
      />
    );
  }

  if (field.field_type === "DROPDOWN") {
    const opts =
      field.options.length > 0
        ? field.options.map((opt) => ({ label: opt.label, value: opt.value }))
        : [{ label: "No options configured", value: "" }];
    return (
      <Selector
        placement="below"
        label={field.label}
        description={field.help_text ?? undefined}
        placeholder={field.placeholder ?? "Select option..."}
        value={typeof value === "string" && value ? value : undefined}
        onChange={(v) => onChange(v ?? "")}
        options={opts}
        isRequired={field.is_required}
        isOptional={!field.is_required}
        status={statusProp}
      />
    );
  }

  if (field.field_type === "FILE_UPLOAD") {
    const meta = asAttachmentMeta(value);
    return (
      <VStack gap={1.5}>
        <FileInput
          label={field.label}
          description={field.help_text ?? "PDF, PNG, JPG, or WEBP (AES-256-GCM encrypted)"}
          accept=".pdf,.png,.jpg,.jpeg,.webp"
          maxSize={5_242_880}
          value={selectedFile}
          onChange={(files) => void handleFilePicked(files)}
          isLoading={uploadBusy || scanningFromPrinter}
          isRequired={field.is_required}
          isOptional={!field.is_required}
          status={statusProp}
        />
        {hasReadyScanner && !isPreviewOnly && (
          <HStack gap={2} vAlign="center" wrap="wrap">
            <Button
              size="sm"
              variant="secondary"
              icon={<ScannerIcon width={14} height={14} />}
              label={
                scanningFromPrinter
                  ? "Scanning Document..."
                  : `Scan via ${scanners[0]?.display_name ?? "USB Printer"}`
              }
              isLoading={scanningFromPrinter}
              isDisabled={uploadBusy || scanningFromPrinter}
              onClick={() => void handleScanViaUsbPrinter("FILE_UPLOAD")}
            />
          </HStack>
        )}
        {meta && (
          <HStack gap={2} vAlign="center" wrap="wrap">
            <Badge label={`Encrypted: ${meta.filename}`} variant="green" />
            <Button
              size="sm"
              variant="ghost"
              icon={<TrashIcon width={14} height={14} />}
              label="Clear"
              onClick={() => {
                setSelectedFile(null);
                onChange(null);
              }}
            />
          </HStack>
        )}
      </VStack>
    );
  }

  if (field.field_type === "CAMERA_CAPTURE") {
    const meta = asAttachmentMeta(value);
    const inputId = `cam-${field.field_key}`;
    return (
      <Field
        label={field.label}
        inputID={inputId}
        description={field.help_text ?? "Live webcam photo capture (stored AES-256-GCM encrypted)"}
        isRequired={field.is_required}
        isOptional={!field.is_required}
        status={statusProp}
      >
        <Card padding={3}>
          <VStack gap={2}>
            <HStack gap={2} vAlign="center" wrap="wrap">
              <Button
                id={inputId}
                size="sm"
                variant="secondary"
                icon={<CameraIcon width={14} height={14} />}
                label={cameraOpen ? "Close Camera" : meta ? "Retake Photo" : "Open Camera"}
                isLoading={uploadBusy}
                onClick={() => (cameraOpen ? stopCamera() : void handleOpenCamera())}
              />
              {hasReadyScanner && !isPreviewOnly && (
                <Button
                  size="sm"
                  variant="secondary"
                  icon={<ScannerIcon width={14} height={14} />}
                  label={
                    scanningFromPrinter
                      ? "Scanning..."
                      : `Scan via ${scanners[0]?.display_name ?? "USB Printer"}`
                  }
                  isLoading={scanningFromPrinter}
                  isDisabled={uploadBusy || scanningFromPrinter}
                  onClick={() => void handleScanViaUsbPrinter("CAMERA_CAPTURE")}
                />
              )}
              {cameraOpen && (
                <Button
                  size="sm"
                  variant="primary"
                  label="Capture Photo"
                  onClick={() => void handleCapturePhoto()}
                />
              )}
              {meta && (
                <>
                  <Badge label={`Captured: ${meta.filename}`} variant="green" />
                  <Button
                    size="sm"
                    variant="ghost"
                    icon={<TrashIcon width={14} height={14} />}
                    label="Remove"
                    onClick={() => onChange(null)}
                  />
                </>
              )}
            </HStack>
            {cameraOpen && (
              <video
                ref={videoRef}
                autoPlay
                playsInline
                muted
                style={{ maxWidth: "100%", maxHeight: 220, borderRadius: 8 }}
              />
            )}
            {meta?.preview_data_url && (
              <img
                src={meta.preview_data_url}
                alt={field.label}
                style={{ maxWidth: 220, maxHeight: 160, borderRadius: 8, objectFit: "cover" }}
              />
            )}
          </VStack>
        </Card>
      </Field>
    );
  }

  return (
    <TextInput
      label={field.label}
      description={
        field.help_text ??
        (field.field_type === "ALPHABETIC"
          ? "Letters and spaces only"
          : field.field_type === "ALPHANUMERIC"
            ? "Letters, digits, and - / _ . only"
            : undefined)
      }
      placeholder={field.placeholder ?? undefined}
      type={field.field_type === "PHONE" ? "tel" : "text"}
      inputMode={field.field_type === "PHONE" ? "tel" : "text"}
      value={typeof value === "string" ? value : ""}
      onChange={(txt) => onChange(txt)}
      isRequired={field.is_required}
      isOptional={!field.is_required}
      status={statusProp}
    />
  );
}

interface DynamicCustomSectionsProps {
  schema: FormTemplateSchemaPayload | null | undefined;
  values: Record<string, unknown>;
  onChangeValue: (fieldKey: string, val: unknown) => void;
  token: string;
  targetScope: FormTargetScope;
  heading?: string;
  isPreviewOnly?: boolean;
}

export function DynamicCustomSections({
  schema,
  values,
  onChangeValue,
  token,
  targetScope,
  heading = "Configured Custom Sections & Fields",
  isPreviewOnly = false,
}: DynamicCustomSectionsProps) {
  if (!schema) return null;
  const sections = getOrderedSections(schema);
  const customSectionPairs = sections
    .map((sec) => ({
      section: sec,
      fields: getVisibleFieldsBySection(schema, sec.section_id).filter(
        (f) => f.source === "CUSTOM"
      ),
    }))
    .filter((item) => item.fields.length > 0);

  if (customSectionPairs.length === 0) return null;

  return (
    <VStack gap={3}>
      <Divider />
      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
        <Heading level={4}>{heading}</Heading>
        <Badge
          label={`${customSectionPairs.reduce((acc, s) => acc + s.fields.length, 0)} Active Custom Field(s)`}
          variant="info"
        />
      </HStack>
      {customSectionPairs.map(({ section, fields }) => (
        <Card key={section.section_id} padding={3}>
          <VStack gap={2}>
            <VStack gap={0}>
              <Text weight="semibold">{section.title}</Text>
              {section.description && (
                <Text type="supporting" color="secondary">
                  {section.description}
                </Text>
              )}
            </VStack>
            <Grid columns={{ minWidth: 235, max: 3 }} gap={3}>
              {fields.map((fld) => (
                <DynamicFieldControl
                  key={fld.field_key}
                  field={fld}
                  value={values[fld.field_key]}
                  onChange={(next) => onChangeValue(fld.field_key, next)}
                  token={token}
                  targetScope={targetScope}
                  isPreviewOnly={isPreviewOnly}
                />
              ))}
            </Grid>
          </VStack>
        </Card>
      ))}
    </VStack>
  );
}

interface DynamicSchemaPreviewProps {
  schema: FormTemplateSchemaPayload;
  token: string;
  targetScope: FormTargetScope;
  onUpdateField?: (fieldKey: string, patch: Partial<FormFieldConfig>) => void;
  onRemoveField?: (field: FormFieldConfig) => void;
  onQuickAddField?: (sectionId: string, fieldType: FormFieldInputType) => void;
  onUpdateSection?: (
    sectionId: string,
    patch: { title?: string; description?: string | null }
  ) => void;
  onAddSection?: () => void;
}

export function DynamicSchemaPreview({
  schema,
  token,
  targetScope,
  onUpdateField,
  onRemoveField,
  onQuickAddField,
  onUpdateSection,
  onAddSection,
}: DynamicSchemaPreviewProps) {
  const [previewValues, setPreviewValues] = useState<Record<string, unknown>>({});
  const [editingSec, setEditingSec] = useState<{
    sectionId: string;
    part: "TITLE" | "DESC";
  } | null>(null);
  const [secDraft, setSecDraft] = useState("");
  const [editingFieldLabel, setEditingFieldLabel] = useState<string | null>(null);
  const [fieldLabelDraft, setFieldLabelDraft] = useState("");
  const [openInfoFieldKey, setOpenInfoFieldKey] = useState<string | null>(null);
  const [addFieldSecId, setAddFieldSecId] = useState<string | null>(null);
  const [newChoiceLabel, setNewChoiceLabel] = useState("");
  const [newChoiceValue, setNewChoiceValue] = useState("");
  const sections = getOrderedSections(schema);
  const canEditInline = Boolean(onUpdateField);

  function commitSecEdit() {
    if (!editingSec || !onUpdateSection) {
      setEditingSec(null);
      return;
    }
    const trimmed = secDraft.trim();
    if (editingSec.part === "TITLE") {
      if (trimmed) onUpdateSection(editingSec.sectionId, { title: trimmed });
    } else {
      onUpdateSection(editingSec.sectionId, { description: trimmed || null });
    }
    setEditingSec(null);
  }

  function commitFieldLabelEdit(fieldKey: string) {
    if (onUpdateField && fieldLabelDraft.trim()) {
      onUpdateField(fieldKey, { label: fieldLabelDraft.trim() });
    }
    setEditingFieldLabel(null);
  }

  return (
    <VStack gap={3}>
      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
        <Heading level={4}>Live User Form Preview</Heading>
        {canEditInline && (
          <Badge
            label="Double-click label or heading to edit · Click (i) for rules"
            variant="info"
          />
        )}
      </HStack>

      {sections.map((sec) => {
        const fields = getVisibleFieldsBySection(schema, sec.section_id);
        const editingTitle =
          editingSec?.sectionId === sec.section_id && editingSec.part === "TITLE";
        const editingDesc =
          editingSec?.sectionId === sec.section_id && editingSec.part === "DESC";
        return (
          <Card key={sec.section_id} padding={4}>
            <VStack gap={3}>
              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                <VStack gap={0.5} style={{ flex: "1 1 280px" }}>
                  {editingTitle ? (
                    <TextInput
                      label="Edit section title"
                      isLabelHidden
                      value={secDraft}
                      onChange={setSecDraft}
                      onEnter={commitSecEdit}
                      onBlur={commitSecEdit}
                      hasAutoFocus
                      width={320}
                    />
                  ) : (
                    <div
                      className={canEditInline ? "afs-inline-editable" : undefined}
                      title={canEditInline ? "Double-click to edit section title" : undefined}
                      onDoubleClick={() => {
                        if (!canEditInline) return;
                        setSecDraft(sec.title);
                        setEditingSec({ sectionId: sec.section_id, part: "TITLE" });
                      }}
                    >
                      <Heading level={4}>{sec.title}</Heading>
                    </div>
                  )}
                  {editingDesc ? (
                    <TextInput
                      label="Edit section subtitle"
                      isLabelHidden
                      value={secDraft}
                      onChange={setSecDraft}
                      onEnter={commitSecEdit}
                      onBlur={commitSecEdit}
                      hasAutoFocus
                      width={360}
                    />
                  ) : sec.description || canEditInline ? (
                    <div
                      className={canEditInline ? "afs-inline-editable" : undefined}
                      title={canEditInline ? "Double-click to edit section subtitle" : undefined}
                      onDoubleClick={() => {
                        if (!canEditInline) return;
                        setSecDraft(sec.description ?? "");
                        setEditingSec({ sectionId: sec.section_id, part: "DESC" });
                      }}
                    >
                      <Text type="supporting" color="secondary">
                        {sec.description || "Double-click to add subtitle"}
                      </Text>
                    </div>
                  ) : null}
                </VStack>
                <HStack gap={1.5} vAlign="center">
                  <Badge label={`${fields.length} field(s)`} variant="neutral" />
                  {canEditInline && onQuickAddField && (
                    <Popover
                      isOpen={addFieldSecId === sec.section_id}
                      onOpenChange={(open) =>
                        setAddFieldSecId(open ? sec.section_id : null)
                      }
                      placement="below"
                      content={
                        <VStack gap={1.5} style={{ minWidth: 230, padding: "0.25rem" }}>
                          <Text weight="semibold" size="sm">
                            Add Field to {sec.title}
                          </Text>
                          <Grid columns={{ minWidth: 100, max: 2 }} gap={1}>
                            {FIELD_TYPE_OPTIONS.slice(0, 10).map((opt) => (
                              <Button
                                key={opt.value}
                                size="sm"
                                variant="secondary"
                                label={opt.shortLabel}
                                onClick={() => {
                                  onQuickAddField(sec.section_id, opt.value);
                                  setAddFieldSecId(null);
                                }}
                              />
                            ))}
                          </Grid>
                        </VStack>
                      }
                    >
                      <Button
                        size="sm"
                        variant="secondary"
                        icon={<PlusIcon width={13} height={13} />}
                        label="Add Field"
                      />
                    </Popover>
                  )}
                </HStack>
              </HStack>

              {fields.length === 0 ? (
                <Text type="supporting" color="secondary">
                  No visible fields assigned to this section yet.
                </Text>
              ) : (
                <Grid columns={{ minWidth: 255, max: 3 }} gap={3}>
                  {fields.map((fld) => {
                    const isInfoOpen = openInfoFieldKey === fld.field_key;
                    const canSwitchType =
                      fld.source === "CUSTOM" ||
                      !STRUCTURAL_BUILTIN_FIELD_KEYS.has(fld.field_key);
                    const isDropdown = fld.field_type === "DROPDOWN";
                    const canEditOptions =
                      isDropdown &&
                      !DB_ENUM_LOCKED_DROPDOWN_KEYS.has(fld.field_key);
                    return (
                      <div key={fld.field_key} className="afs-live-field-card">
                        <VStack gap={1.5}>
                          {canEditInline && (
                            <HStack hAlign="between" vAlign="center" gap={1}>
                              {editingFieldLabel === fld.field_key ? (
                                <TextInput
                                  label="Edit field label"
                                  isLabelHidden
                                  size="sm"
                                  value={fieldLabelDraft}
                                  onChange={setFieldLabelDraft}
                                  onEnter={() =>
                                    commitFieldLabelEdit(fld.field_key)
                                  }
                                  onBlur={() =>
                                    commitFieldLabelEdit(fld.field_key)
                                  }
                                  hasAutoFocus
                                  width="100%"
                                />
                              ) : (
                                <div
                                  className="afs-inline-editable"
                                  title="Double-click label to rename & click outside to save"
                                  style={{ flex: 1, minWidth: 0 }}
                                  onDoubleClick={() => {
                                    setFieldLabelDraft(fld.label);
                                    setEditingFieldLabel(fld.field_key);
                                  }}
                                >
                                  <Text type="code" size="sm" color="secondary">
                                    {fld.field_key}
                                    {fld.is_required ? " *" : ""}
                                  </Text>
                                </div>
                              )}
                              <Popover
                                isOpen={isInfoOpen}
                                onOpenChange={(open) => {
                                  setOpenInfoFieldKey(open ? fld.field_key : null);
                                  setNewChoiceLabel("");
                                  setNewChoiceValue("");
                                }}
                                placement="below"
                                content={
                                  <VStack
                                    gap={2}
                                    style={{ width: 290, maxWidth: "85vw", padding: "0.25rem" }}
                                  >
                                    <HStack hAlign="between" vAlign="center">
                                      <Text weight="semibold" size="sm">
                                        {fld.label}
                                      </Text>
                                      <Badge
                                        label={
                                          fld.is_core_locked
                                            ? "Core"
                                            : fld.source === "CUSTOM"
                                              ? "Custom"
                                              : "Built-In"
                                        }
                                        variant={fld.is_core_locked ? "yellow" : "info"}
                                      />
                                    </HStack>

                                    <TextInput
                                      label="Label"
                                      size="sm"
                                      value={fld.label}
                                      onChange={(next) =>
                                        onUpdateField?.(fld.field_key, { label: next })
                                      }
                                    />
                                    <TextInput
                                      label="Placeholder"
                                      size="sm"
                                      value={fld.placeholder ?? ""}
                                      onChange={(next) =>
                                        onUpdateField?.(fld.field_key, {
                                          placeholder: next || null,
                                        })
                                      }
                                      placeholder="Light hint text..."
                                    />

                                    <HStack hAlign="between" vAlign="center" gap={2}>
                                      <Switch
                                        label="Mandatory"
                                        size="sm"
                                        value={fld.is_required}
                                        isDisabled={fld.is_core_locked}
                                        onChange={(checked) =>
                                          onUpdateField?.(fld.field_key, {
                                            is_required: checked,
                                          })
                                        }
                                      />
                                      <Switch
                                        label="Visible"
                                        size="sm"
                                        value={fld.is_visible}
                                        isDisabled={fld.is_core_locked}
                                        onChange={(checked) =>
                                          onUpdateField?.(fld.field_key, {
                                            is_visible: checked,
                                          })
                                        }
                                      />
                                    </HStack>

                                    {canSwitchType && (
                                      <Selector
                                        placement="below"
                                        size="sm"
                                        label="Field Input Type"
                                        value={fld.field_type}
                                        options={FIELD_TYPE_OPTIONS.map((opt) => ({
                                          label: opt.shortLabel,
                                          value: opt.value,
                                        }))}
                                        onChange={(nextType) => {
                                          const ftype =
                                            nextType as FormFieldInputType;
                                          onUpdateField?.(fld.field_key, {
                                            field_type: ftype,
                                            options:
                                              ftype === "DROPDOWN" &&
                                              fld.options.length === 0
                                                ? [
                                                    {
                                                      value: "OPTION_1",
                                                      label: "Option 1",
                                                    },
                                                    {
                                                      value: "OPTION_2",
                                                      label: "Option 2",
                                                    },
                                                  ]
                                                : fld.options,
                                          });
                                        }}
                                      />
                                    )}

                                    <VStack gap={1}>
                                      <HStack hAlign="between" vAlign="center">
                                        <Text size="sm" weight="semibold">
                                          Validation Regex Rule
                                        </Text>
                                        {fld.regex_pattern && (
                                          <Button
                                            size="sm"
                                            variant="ghost"
                                            label="Clear Rule"
                                            onClick={() =>
                                              onUpdateField?.(fld.field_key, {
                                                regex_pattern: null,
                                              })
                                            }
                                          />
                                        )}
                                      </HStack>
                                      <TextInput
                                        label="Regex Pattern"
                                        isLabelHidden
                                        size="sm"
                                        value={fld.regex_pattern ?? ""}
                                        onChange={(next) =>
                                          onUpdateField?.(fld.field_key, {
                                            regex_pattern: next || null,
                                          })
                                        }
                                        placeholder="Optional regex (empty = unrestricted)"
                                      />
                                    </VStack>

                                    {canEditOptions && (
                                      <VStack gap={1}>
                                        <Text size="sm" weight="semibold">
                                          Dropdown Choices ({fld.options.length})
                                        </Text>
                                        {fld.options.map((opt, idx) => (
                                          <HStack
                                            key={`${opt.value}-${idx}`}
                                            gap={1}
                                            vAlign="center"
                                          >
                                            <TextInput
                                              label="Choice label"
                                              isLabelHidden
                                              size="sm"
                                              value={opt.label}
                                              onChange={(lbl) => {
                                                const nextOpts = fld.options.map(
                                                  (o, i) =>
                                                    i === idx ? { ...o, label: lbl } : o
                                                );
                                                onUpdateField?.(fld.field_key, {
                                                  options: nextOpts,
                                                });
                                              }}
                                            />
                                            {fld.options.length > 1 && (
                                              <Button
                                                size="sm"
                                                variant="ghost"
                                                label="×"
                                                onClick={() =>
                                                  onUpdateField?.(fld.field_key, {
                                                    options: fld.options.filter(
                                                      (_, i) => i !== idx
                                                    ),
                                                  })
                                                }
                                              />
                                            )}
                                          </HStack>
                                        ))}
                                        <HStack gap={1} vAlign="end">
                                          <TextInput
                                            label="New option"
                                            isLabelHidden
                                            size="sm"
                                            value={newChoiceLabel}
                                            placeholder="Add choice label..."
                                            onChange={(val) => {
                                              setNewChoiceLabel(val);
                                              setNewChoiceValue(
                                                val
                                                  .trim()
                                                  .toUpperCase()
                                                  .replace(/[^A-Z0-9]+/g, "_")
                                                  .replace(/^_|_$/g, "") || "CHOICE"
                                              );
                                            }}
                                          />
                                          <Button
                                            size="sm"
                                            variant="secondary"
                                            label="Add"
                                            isDisabled={!newChoiceLabel.trim()}
                                            onClick={() => {
                                              const lbl = newChoiceLabel.trim();
                                              if (!lbl) return;
                                              const code =
                                                newChoiceValue ||
                                                `OPT_${fld.options.length + 1}`;
                                              onUpdateField?.(fld.field_key, {
                                                options: [
                                                  ...fld.options,
                                                  { value: code, label: lbl },
                                                ],
                                              });
                                              setNewChoiceLabel("");
                                              setNewChoiceValue("");
                                            }}
                                          />
                                        </HStack>
                                      </VStack>
                                    )}

                                    <Selector
                                      placement="below"
                                      size="sm"
                                      label="Section Placement"
                                      value={fld.section_id}
                                      options={sections.map((s) => ({
                                        label: s.title,
                                        value: s.section_id,
                                      }))}
                                      onChange={(nextSec) =>
                                        onUpdateField?.(fld.field_key, {
                                          section_id: nextSec,
                                        })
                                      }
                                    />

                                    {!fld.is_core_locked && onRemoveField && (
                                      <Button
                                        size="sm"
                                        variant="secondary"
                                        icon={<TrashIcon width={13} height={13} />}
                                        label={
                                          fld.source === "CUSTOM"
                                            ? "Delete Custom Field"
                                            : "Hide Built-In Field"
                                        }
                                        onClick={() => {
                                          setOpenInfoFieldKey(null);
                                          onRemoveField(fld);
                                        }}
                                      />
                                    )}
                                  </VStack>
                                }
                              >
                                <IconButton
                                  size="sm"
                                  variant="ghost"
                                  icon={<InfoIcon width={14} height={14} />}
                                  label={`Rules & settings for ${fld.label}`}
                                />
                              </Popover>
                            </HStack>
                          )}
                          <div
                            onDoubleClick={() => {
                              if (!canEditInline) return;
                              setFieldLabelDraft(fld.label);
                              setEditingFieldLabel(fld.field_key);
                            }}
                          >
                            <DynamicFieldControl
                              field={fld}
                              value={previewValues[fld.field_key] ?? fld.default_value}
                              onChange={(next) =>
                                setPreviewValues((prev) => ({
                                  ...prev,
                                  [fld.field_key]: next,
                                }))
                              }
                              token={token}
                              targetScope={targetScope}
                              isPreviewOnly
                            />
                          </div>
                        </VStack>
                      </div>
                    );
                  })}
                </Grid>
              )}
            </VStack>
          </Card>
        );
      })}

      {canEditInline && onAddSection && (
        <HStack hAlign="start">
          <Button
            size="sm"
            variant="secondary"
            icon={<PlusIcon width={14} height={14} />}
            label="Add New Section"
            onClick={onAddSection}
          />
        </HStack>
      )}
    </VStack>
  );
}
