import { apiRequestBlob } from "../api/client";
import type {
  FormFieldConfig,
  FormFieldInputType,
  FormFieldOption,
  FormSectionConfig,
  FormTargetScope,
  FormTemplateResponse,
  FormTemplateSchemaPayload,
} from "../api/types";

export const FORM_TARGET_META: Record<
  FormTargetScope,
  { label: string; group: "PASS" | "VEHICLE" | "VISITOR" | "OPERATOR"; description: string }
> = {
  PASS_MASTER_PERSONNEL: {
    label: "Pass: Master Personnel",
    group: "PASS",
    description: "IAF Serving, Defence Civilian, Allied/DRDO, and DSC personnel passes",
  },
  PASS_DEPENDENT_FAMILY: {
    label: "Pass: Family Dependent (.F)",
    group: "PASS",
    description: "Spouses, children, and dependents linked to station employees",
  },
  PASS_DOMESTIC_AND_GUEST: {
    label: "Pass: Domestic & Guest (.S/.G)",
    group: "PASS",
    description: "Domestic helpers, drivers, cooks, and quarter guests",
  },
  PASS_CONTRACTOR_INSTITUTIONAL: {
    label: "Pass: Contractor & Shop",
    group: "PASS",
    description: "MES workers, partner agencies, canteens, and commercial shops",
  },
  PASS_SCHOOL_AND_VETERAN: {
    label: "Pass: KV School & Veteran",
    group: "PASS",
    description: "KV School students/guardians and Ex-Servicemen fast-track passes",
  },
  VEHICLE_ENROLLMENT: {
    label: "Vehicle Registration (.C1/.C2)",
    group: "VEHICLE",
    description: "Vehicle permit enrollment, compliance certificates, and RFID tags",
  },
  VISITOR_PASS: {
    label: "Visitor Pass Check-In",
    group: "VISITOR",
    description: "Daily visitor pass form, security zone, escort, and RFID pool",
  },
  OPERATOR_REGISTRATION: {
    label: "User / Operator Registration",
    group: "OPERATOR",
    description: "Console operator, verifier, clerk, and sentry account creation",
  },
};

export const FIELD_TYPE_OPTIONS: readonly {
  value: FormFieldInputType;
  label: string;
  shortLabel: string;
  group: "TEXT" | "NUMBER" | "DATETIME" | "CHOICE" | "MEDIA";
  hint: string;
  defaultLabel: string;
  supportsOptions?: boolean;
  supportsNumericBounds?: boolean;
  supportsRegex?: boolean;
}[] = [
  {
    value: "TEXT",
    label: "Text (Free Text)",
    shortLabel: "Text",
    group: "TEXT",
    hint: "Any words, symbols, or notes",
    defaultLabel: "New Text Field",
    supportsRegex: true,
  },
  {
    value: "ALPHABETIC",
    label: "Alphabetic Only (Letters & Spaces)",
    shortLabel: "Alphabetic",
    group: "TEXT",
    hint: "Letters & spaces only (names)",
    defaultLabel: "New Alphabetic Field",
    supportsRegex: true,
  },
  {
    value: "ALPHANUMERIC",
    label: "Alphanumeric (Letters & Numbers)",
    shortLabel: "Alphanumeric",
    group: "TEXT",
    hint: "Serials, passes, IDs",
    defaultLabel: "New Code / Serial",
    supportsRegex: true,
  },
  {
    value: "NUMBER_INT",
    label: "Whole Number (Integer)",
    shortLabel: "Number",
    group: "NUMBER",
    hint: "Whole counts or years",
    defaultLabel: "New Number",
    supportsNumericBounds: true,
  },
  {
    value: "NUMBER_DECIMAL",
    label: "Decimal Number",
    shortLabel: "Decimal",
    group: "NUMBER",
    hint: "Weights, amounts, BAC",
    defaultLabel: "New Decimal Value",
    supportsNumericBounds: true,
  },
  {
    value: "PHONE",
    label: "Phone / Mobile Number",
    shortLabel: "Phone",
    group: "NUMBER",
    hint: "Contact telephone number",
    defaultLabel: "Contact Phone Number",
  },
  {
    value: "DATE",
    label: "Date (YYYY-MM-DD)",
    shortLabel: "Date",
    group: "DATETIME",
    hint: "Calendar date picker",
    defaultLabel: "New Date",
  },
  {
    value: "TIME",
    label: "Time (HH:MM)",
    shortLabel: "Time",
    group: "DATETIME",
    hint: "Clock time picker",
    defaultLabel: "New Time",
  },
  {
    value: "DATETIME",
    label: "Date & Time",
    shortLabel: "Date & Time",
    group: "DATETIME",
    hint: "Combined date & time",
    defaultLabel: "New Date & Time",
  },
  {
    value: "DROPDOWN",
    label: "Dropdown Selector",
    shortLabel: "Dropdown",
    group: "CHOICE",
    hint: "Custom list of selectable choices",
    defaultLabel: "New Dropdown Choice",
    supportsOptions: true,
  },
  {
    value: "BOOLEAN",
    label: "Yes / No Toggle",
    shortLabel: "Yes / No",
    group: "CHOICE",
    hint: "Switch for Yes / No answers",
    defaultLabel: "New Yes / No Question",
  },
  {
    value: "FILE_UPLOAD",
    label: "File Upload (PDF / Image, Encrypted)",
    shortLabel: "File Upload",
    group: "MEDIA",
    hint: "Upload encrypted PDF / image",
    defaultLabel: "Upload Document",
  },
  {
    value: "CAMERA_CAPTURE",
    label: "Camera Photo Capture (Encrypted)",
    shortLabel: "Camera",
    group: "MEDIA",
    hint: "Live webcam snapshot",
    defaultLabel: "Camera Photo Capture",
  },
];

export const DROPDOWN_OPTION_PRESETS: readonly {
  id: string;
  label: string;
  defaultValue: string;
  options: FormFieldOption[];
}[] = [
  {
    id: "YES_NO",
    label: "Yes / No",
    defaultValue: "YES",
    options: [
      { value: "YES", label: "Yes" },
      { value: "NO", label: "No" },
    ],
  },
  {
    id: "YES_NO_NA",
    label: "Yes / No / N/A",
    defaultValue: "YES",
    options: [
      { value: "YES", label: "Yes" },
      { value: "NO", label: "No" },
      { value: "NA", label: "Not Applicable" },
    ],
  },
  {
    id: "BLOOD_GROUP",
    label: "Blood Groups",
    defaultValue: "O_POS",
    options: [
      { value: "O_POS", label: "O+" },
      { value: "O_NEG", label: "O-" },
      { value: "A_POS", label: "A+" },
      { value: "A_NEG", label: "A-" },
      { value: "B_POS", label: "B+" },
      { value: "B_NEG", label: "B-" },
      { value: "AB_POS", label: "AB+" },
      { value: "AB_NEG", label: "AB-" },
    ],
  },
  {
    id: "SHIFT",
    label: "Duty Shifts",
    defaultValue: "GENERAL",
    options: [
      { value: "GENERAL", label: "General Day Shift" },
      { value: "MORNING", label: "Morning Shift" },
      { value: "EVENING", label: "Evening Shift" },
      { value: "NIGHT", label: "Night Duty" },
    ],
  },
  {
    id: "CLEARANCE",
    label: "Verification Tier",
    defaultValue: "VERIFIED",
    options: [
      { value: "VERIFIED", label: "Verified" },
      { value: "PROVISIONAL", label: "Provisional" },
      { value: "PENDING", label: "Pending Review" },
    ],
  },
];

export function fieldTypeLabel(fieldType: FormFieldInputType): string {
  return (
    FIELD_TYPE_OPTIONS.find((opt) => opt.value === fieldType)?.label ?? fieldType
  );
}

export function slugifyFieldKey(raw: string): string {
  const cleaned = raw
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "");
  if (!cleaned) return "custom_field";
  return /^[a-z]/.test(cleaned) ? cleaned.slice(0, 60) : `f_${cleaned.slice(0, 58)}`;
}

export function slugifyTemplateKey(raw: string): string {
  const cleaned = raw
    .trim()
    .toUpperCase()
    .replace(/[^A-Z0-9_-]+/g, "_")
    .replace(/^[_-]+|[_-]+$/g, "");
  return cleaned.slice(0, 60) || "CUSTOM_FORM_1";
}

export function getOrderedSections(
  schema: FormTemplateSchemaPayload
): FormSectionConfig[] {
  return [...schema.sections].sort((a, b) => a.order - b.order);
}

export function getVisibleFieldsBySection(
  schema: FormTemplateSchemaPayload,
  sectionId: string
): FormFieldConfig[] {
  return schema.fields
    .filter((f) => f.is_visible && f.section_id === sectionId)
    .sort((a, b) => a.order - b.order);
}

export function getOrderedVisibleFields(
  schema: FormTemplateSchemaPayload
): FormFieldConfig[] {
  const secOrder = new Map<string, number>();
  getOrderedSections(schema).forEach((s, idx) => secOrder.set(s.section_id, idx));
  return schema.fields
    .filter((f) => f.is_visible)
    .sort((a, b) => {
      const sa = secOrder.get(a.section_id) ?? 9999;
      const sb = secOrder.get(b.section_id) ?? 9999;
      if (sa !== sb) return sa - sb;
      return a.order - b.order;
    });
}

export function getRemovedBuiltinFields(
  schema: FormTemplateSchemaPayload
): FormFieldConfig[] {
  return schema.fields.filter((f) => f.source === "BUILTIN" && !f.is_visible);
}

export function getCustomFieldsFromSchema(
  schema: FormTemplateSchemaPayload | null | undefined
): FormFieldConfig[] {
  if (!schema) return [];
  return getOrderedVisibleFields(schema).filter((f) => f.source === "CUSTOM");
}

export function isBuiltinFieldVisible(
  schema: FormTemplateSchemaPayload | null | undefined,
  fieldKey: string,
  fallbackVisible = true
): boolean {
  if (!schema) return fallbackVisible;
  const found = schema.fields.find((f) => f.field_key === fieldKey);
  return found ? found.is_visible : fallbackVisible;
}

export function isBuiltinFieldRequired(
  schema: FormTemplateSchemaPayload | null | undefined,
  fieldKey: string,
  fallbackRequired = false
): boolean {
  if (!schema) return fallbackRequired;
  const found = schema.fields.find((f) => f.field_key === fieldKey);
  if (!found || !found.is_visible) return false;
  return found.is_required;
}

export const DB_ENUM_LOCKED_DROPDOWN_KEYS = new Set<string>([
  "category",
  "residency_type",
  "pv_status",
  "sponsor_type",
  "plate_format",
  "vehicle_category",
  "assigned_zone",
  "checked_in_gate_id",
  "role",
]);

export const STRUCTURAL_BUILTIN_FIELD_KEYS = new Set<string>([
  "category",
  "residency_type",
  "pv_status",
  "gov_id_verified_offline",
  "is_govt_employee",
  "valid_from",
  "valid_until",
  "pv_valid_until",
  "sponsor_identity_id",
  "sponsor_type",
  "owner_identity_id",
  "plate_number",
  "plate_format",
  "vehicle_category",
  "service_or_emp_no",
  "service_no",
  "rc_expiry",
  "dl_expiry",
  "insurance_expiry",
  "puc_expiry",
  "exempt_puc",
  "exempt_insurance",
  "permit_valid_from",
  "permit_valid_until",
  "assigned_zone",
  "host_identity_id",
  "escort_identity_id",
  "checked_in_gate_id",
  "rfid_card_number",
  "role",
  "password",
  "can_approve_passes",
  "enroll_on_frt",
]);

export const MUTABLE_BUILTIN_TYPES = new Set<FormFieldInputType>([
  "TEXT",
  "ALPHABETIC",
  "ALPHANUMERIC",
  "DROPDOWN",
  "PHONE",
  "NUMBER_INT",
  "NUMBER_DECIMAL",
  "DATE",
  "TIME",
  "DATETIME",
]);

export function isFieldTypeMutable(field: FormFieldConfig): boolean {
  return (
    field.source === "CUSTOM" ||
    !STRUCTURAL_BUILTIN_FIELD_KEYS.has(field.field_key)
  );
}

export function isDbEnumLockedDropdown(field: FormFieldConfig): boolean {
  return (
    field.source === "BUILTIN" &&
    DB_ENUM_LOCKED_DROPDOWN_KEYS.has(field.field_key)
  );
}

export function canAddDropdownChoices(field: FormFieldConfig): boolean {
  if (field.field_type !== "DROPDOWN") return false;
  return field.source === "CUSTOM" || !isDbEnumLockedDropdown(field);
}

export function getAllowedFieldTypesForField(field: FormFieldConfig) {
  if (field.source === "CUSTOM") {
    return FIELD_TYPE_OPTIONS;
  }
  if (!isFieldTypeMutable(field)) {
    return FIELD_TYPE_OPTIONS.filter((t) => t.value === field.field_type);
  }
  return FIELD_TYPE_OPTIONS.filter((t) => MUTABLE_BUILTIN_TYPES.has(t.value));
}

export function getBuiltinFieldConfig(
  schema: FormTemplateSchemaPayload | null | undefined,
  fieldKey: string
): FormFieldConfig | undefined {
  return schema?.fields.find((f) => f.field_key === fieldKey);
}

export function getBuiltinFieldLabel(
  schema: FormTemplateSchemaPayload | null | undefined,
  fieldKey: string,
  fallbackLabel: string
): string {
  if (!schema) return fallbackLabel;
  const found = schema.fields.find((f) => f.field_key === fieldKey);
  return found?.label ?? fallbackLabel;
}

export function getBuiltinFieldPlaceholder(
  schema: FormTemplateSchemaPayload | null | undefined,
  fieldKey: string,
  fallbackPlaceholder?: string
): string | undefined {
  if (!schema) return fallbackPlaceholder;
  const found = schema.fields.find((f) => f.field_key === fieldKey);
  return found?.placeholder ?? fallbackPlaceholder;
}

export function getBuiltinFieldHelpText(
  schema: FormTemplateSchemaPayload | null | undefined,
  fieldKey: string,
  fallbackHelp?: string
): string | undefined {
  if (!schema) return fallbackHelp;
  const found = schema.fields.find((f) => f.field_key === fieldKey);
  return found?.help_text ?? fallbackHelp;
}

export function validateCustomFieldEntry(
  fld: FormFieldConfig,
  rawVal: unknown
): string | null {
  if (!fld.is_visible || fld.source !== "CUSTOM") return null;
  const isEmpty =
    rawVal === undefined ||
    rawVal === null ||
    (typeof rawVal === "string" && rawVal.trim() === "");

  if (isEmpty) {
    return fld.is_required ? `Field "${fld.label}" is mandatory.` : null;
  }

  if (fld.field_type === "ALPHABETIC" && typeof rawVal === "string") {
    if (!/^[A-Za-z][A-Za-z\s.'-]*$/.test(rawVal.trim())) {
      return `Field "${fld.label}" allows alphabetic characters only.`;
    }
  }
  if (fld.field_type === "ALPHANUMERIC" && typeof rawVal === "string") {
    if (!/^[A-Za-z0-9][A-Za-z0-9\s/_.-]*$/.test(rawVal.trim())) {
      return `Field "${fld.label}" allows letters, numbers, and - / _ . only.`;
    }
  }
  if (fld.field_type === "PHONE" && typeof rawVal === "string") {
    const digits = rawVal.replace(/\D/g, "");
    if (digits.length < 7 || digits.length > 15) {
      return `Field "${fld.label}" requires a valid 7-15 digit phone number.`;
    }
  }
  if (
    (fld.field_type === "NUMBER_INT" || fld.field_type === "NUMBER_DECIMAL") &&
    typeof rawVal === "number"
  ) {
    if (fld.min_value !== null && rawVal < fld.min_value) {
      return `Field "${fld.label}" must be at least ${fld.min_value}.`;
    }
    if (fld.max_value !== null && rawVal > fld.max_value) {
      return `Field "${fld.label}" must not exceed ${fld.max_value}.`;
    }
  }
  if (fld.regex_pattern && typeof rawVal === "string") {
    try {
      const re = new RegExp(`^(?:${fld.regex_pattern})$`);
      if (!re.test(rawVal.trim())) {
        return `Field "${fld.label}" does not match the required format.`;
      }
    } catch {
      // Ignore malformed pattern client-side; backend validates deterministically
    }
  }
  return null;
}

export function readFileAsBase64(
  file: File
): Promise<{ b64: string; dataUrl: string }> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const dataUrl = String(reader.result ?? "");
      const commaIdx = dataUrl.indexOf(",");
      resolve({
        b64: commaIdx >= 0 ? dataUrl.slice(commaIdx + 1) : dataUrl,
        dataUrl,
      });
    };
    reader.onerror = () =>
      reject(new Error(`Unable to read selected file ${file.name}`));
    reader.readAsDataURL(file);
  });
}

export async function downloadExcelFile(
  path: string,
  token: string,
  fallbackFilename: string
): Promise<void> {
  const blob = await apiRequestBlob(path, { token });
  if (!blob || blob.size === 0) {
    throw new Error("Server returned an empty Excel workbook (0 bytes).");
  }
  const objectUrl = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = objectUrl;
  anchor.download = fallbackFilename;
  anchor.style.display = "none";
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 2000);
}

export function buildTemplateLookupMap(
  templates: FormTemplateResponse[]
): Record<string, FormTemplateResponse> {
  const map: Record<string, FormTemplateResponse> = {};
  for (const tpl of templates) {
    map[tpl.template_key] = tpl;
  }
  return map;
}

export function sanitizeCustomMetadataForSubmit(
  schema: FormTemplateSchemaPayload | null | undefined,
  values: Record<string, unknown>,
  legacyFields: { field_key: string }[] = []
): Record<string, unknown> {
  const cleaned: Record<string, unknown> = {};
  const keys = new Set<string>();
  for (const cf of getCustomFieldsFromSchema(schema)) {
    keys.add(cf.field_key);
  }
  for (const lf of legacyFields) {
    keys.add(lf.field_key);
  }
  for (const key of keys) {
    const val = values[key];
    if (val === undefined || val === null) continue;
    if (typeof val === "string" && val.trim() === "") continue;
    if (typeof val === "object" && !Array.isArray(val)) {
      const obj = val as Record<string, unknown>;
      if (typeof obj.attachment_id === "string") {
        cleaned[key] = {
          attachment_id: obj.attachment_id,
          filename: obj.filename,
          mime_type: obj.mime_type,
          capture_source: obj.capture_source,
          ...(typeof obj.byte_size === "number" ? { byte_size: obj.byte_size } : {}),
        };
        continue;
      }
    }
    cleaned[key] = val;
  }
  return cleaned;
}

export function validateSchemaCustomFields(
  schema: FormTemplateSchemaPayload | null | undefined,
  values: Record<string, unknown>
): string | null {
  for (const cf of getCustomFieldsFromSchema(schema)) {
    const err = validateCustomFieldEntry(cf, values[cf.field_key]);
    if (err) return err;
  }
  return null;
}

export function collectDefaultCustomValues(
  schema: FormTemplateSchemaPayload | null | undefined,
  prev: Record<string, unknown>
): Record<string, unknown> {
  if (!schema) return prev;
  let changed = false;
  const next = { ...prev };
  for (const cf of getCustomFieldsFromSchema(schema)) {
    if (
      cf.default_value !== null &&
      cf.default_value !== undefined &&
      (next[cf.field_key] === undefined || next[cf.field_key] === "")
    ) {
      next[cf.field_key] = cf.default_value;
      changed = true;
    }
  }
  return changed ? next : prev;
}
