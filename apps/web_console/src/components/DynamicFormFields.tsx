import { useEffect, useRef, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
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
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { Selector } from "@astryxdesign/core/Selector";
import { Switch } from "@astryxdesign/core/Switch";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { TimeInput } from "@astryxdesign/core/TimeInput";
import { VStack } from "@astryxdesign/core/VStack";
import { apiRequest } from "../api/client";
import type {
  FormAttachmentSummaryResponse,
  FormFieldConfig,
  FormTargetScope,
  FormTemplateSchemaPayload,
} from "../api/types";
import {
  getBuiltinFieldConfig,
  getOrderedSections,
  getVisibleFieldsBySection,
  readFileAsBase64,
  validateCustomFieldEntry,
} from "../utils/formTemplates";
import { toIsoDateString, toIsoTimeString } from "../utils/humanLabels";
import { formatOperatorError } from "./FeedbackBanner";
import { CameraIcon, TrashIcon } from "./Icons";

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
      <TimeInput
        label={label}
        description={description}
        hourFormat="24h"
        presentation="native"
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
      <TimeInput
        label={field.label}
        description={field.help_text ?? undefined}
        value={toBrandedTime(value)}
        onChange={(t) => onChange(t ?? "")}
        hourFormat="24h"
        presentation="native"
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
          isLoading={uploadBusy}
          isRequired={field.is_required}
          isOptional={!field.is_required}
          status={statusProp}
        />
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
}

export function DynamicSchemaPreview({
  schema,
  token,
  targetScope,
}: DynamicSchemaPreviewProps) {
  const [previewValues, setPreviewValues] = useState<Record<string, unknown>>({});
  const sections = getOrderedSections(schema);

  return (
    <VStack gap={3}>
      <Banner
        status="info"
        title="Interactive Live Form Preview"
        description="This preview reflects the exact section hierarchy, field titles, types, mandatory markers, and field order users will see after publishing."
        collapsible={false}
      />
      {sections.map((sec) => {
        const fields = getVisibleFieldsBySection(schema, sec.section_id);
        return (
          <Card key={sec.section_id} padding={4}>
            <VStack gap={3}>
              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                <VStack gap={0}>
                  <Heading level={4}>{sec.title}</Heading>
                  {sec.description && (
                    <Text type="supporting" color="secondary">
                      {sec.description}
                    </Text>
                  )}
                </VStack>
                <Badge label={`${fields.length} field(s)`} variant="neutral" />
              </HStack>
              {fields.length === 0 ? (
                <Text type="supporting" color="secondary">
                  No visible fields assigned to this section yet.
                </Text>
              ) : (
                <Grid columns={{ minWidth: 240, max: 3 }} gap={3}>
                  {fields.map((fld) => (
                    <DynamicFieldControl
                      key={fld.field_key}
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
                  ))}
                </Grid>
              )}
            </VStack>
          </Card>
        );
      })}
    </VStack>
  );
}
