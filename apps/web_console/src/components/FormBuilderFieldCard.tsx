import { useEffect, useState, type DragEvent, type ReactNode } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Divider } from "@astryxdesign/core/Divider";
import { Grid } from "@astryxdesign/core/Grid";
import { HStack } from "@astryxdesign/core/HStack";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { Popover } from "@astryxdesign/core/Popover";
import { StackItem } from "@astryxdesign/core/Stack";
import { Switch } from "@astryxdesign/core/Switch";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import type {
  FormFieldConfig,
  FormFieldInputType,
  FormFieldOption,
} from "../api/types";
import {
  canAddDropdownChoices,
  DROPDOWN_OPTION_PRESETS,
  FIELD_TYPE_OPTIONS,
  getAllowedFieldTypesForField,
  isDbEnumLockedDropdown,
  isFieldTypeMutable,
} from "../utils/formTemplates";
import {
  ArrowDownIcon,
  ArrowUpIcon,
  CalendarIcon,
  CameraIcon,
  ClockIcon,
  DragGripIcon,
  EditPencilIcon,
  HashIcon,
  ListDropdownIcon,
  PhoneIcon,
  PlusIcon,
  ToggleIcon,
  TrashIcon,
  TypeTextIcon,
  UploadIcon,
} from "./Icons";

export function iconForFieldType(fieldType: FormFieldInputType): ReactNode {
  switch (fieldType) {
    case "NUMBER_INT":
    case "NUMBER_DECIMAL":
      return <HashIcon width={14} height={14} />;
    case "DATE":
    case "DATETIME":
      return <CalendarIcon width={14} height={14} />;
    case "TIME":
      return <ClockIcon width={14} height={14} />;
    case "PHONE":
      return <PhoneIcon width={14} height={14} />;
    case "DROPDOWN":
      return <ListDropdownIcon width={14} height={14} />;
    case "BOOLEAN":
      return <ToggleIcon width={14} height={14} />;
    case "FILE_UPLOAD":
      return <UploadIcon width={14} height={14} />;
    case "CAMERA_CAPTURE":
      return <CameraIcon width={14} height={14} />;
    case "TEXT":
    case "ALPHABETIC":
    case "ALPHANUMERIC":
    default:
      return <TypeTextIcon width={14} height={14} />;
  }
}

const TYPE_GROUP_TITLES: Record<
  "TEXT" | "NUMBER" | "DATETIME" | "CHOICE" | "MEDIA",
  string
> = {
  TEXT: "Text & Codes",
  NUMBER: "Numbers & Contact",
  DATETIME: "Date & Time",
  CHOICE: "Dropdown & Toggle",
  MEDIA: "Files & Camera",
};

interface FormBuilderFieldCardProps {
  field: FormFieldConfig;
  isFirst: boolean;
  isLast: boolean;
  autoFocusTitle?: boolean;
  dropIndicator?: "before" | "after" | null;
  onUpdate: (patch: Partial<FormFieldConfig>) => void;
  onRemove: () => void;
  onMoveStep: (dir: -1 | 1) => void;
  onDragStartField: (e: DragEvent<HTMLElement>) => void;
  onDragOverField: (e: DragEvent<HTMLElement>, position: "before" | "after") => void;
  onDropOnField: (e: DragEvent<HTMLElement>, position: "before" | "after") => void;
  onDragEnd: () => void;
}

export function FormBuilderFieldCard({
  field,
  isFirst,
  isLast,
  autoFocusTitle = false,
  dropIndicator = null,
  onUpdate,
  onRemove,
  onMoveStep,
  onDragStartField,
  onDragOverField,
  onDropOnField,
  onDragEnd,
}: FormBuilderFieldCardProps) {
  const [editingPart, setEditingPart] = useState<
    "LABEL" | "PLACEHOLDER" | "DEFAULT" | "HELP" | null
  >(() => (autoFocusTitle ? "LABEL" : null));

  const [labelDraft, setLabelDraft] = useState(field.label);
  const [placeholderDraft, setPlaceholderDraft] = useState(field.placeholder ?? "");
  const [defaultDraft, setDefaultDraft] = useState(
    field.default_value !== null && field.default_value !== undefined
      ? String(field.default_value)
      : ""
  );
  const [helpDraft, setHelpDraft] = useState(field.help_text ?? "");

  const [typePopoverOpen, setTypePopoverOpen] = useState(false);
  const [showAdvanced, setShowAdvanced] = useState(false);

  // Dropdown inline option editing state
  const [editingOptionIdx, setEditingOptionIdx] = useState<number | null>(null);
  const [optionLabelDraft, setOptionLabelDraft] = useState("");
  const [newOptionLabel, setNewOptionLabel] = useState("");

  useEffect(() => {
    setLabelDraft(field.label);
  }, [field.label]);

  useEffect(() => {
    setPlaceholderDraft(field.placeholder ?? "");
  }, [field.placeholder]);

  useEffect(() => {
    setDefaultDraft(
      field.default_value !== null && field.default_value !== undefined
        ? String(field.default_value)
        : ""
    );
  }, [field.default_value]);

  useEffect(() => {
    setHelpDraft(field.help_text ?? "");
  }, [field.help_text]);

  useEffect(() => {
    if (autoFocusTitle) {
      setEditingPart("LABEL");
    }
  }, [autoFocusTitle]);

  const typeMeta =
    FIELD_TYPE_OPTIONS.find((t) => t.value === field.field_type) ??
    FIELD_TYPE_OPTIONS[0]!;
  const isCustom = field.source === "CUSTOM";
  const canSwitchType = isFieldTypeMutable(field);
  const allowedTypes = getAllowedFieldTypesForField(field);
  const allowedTypeSet = new Set(allowedTypes.map((t) => t.value));
  const isEnumLocked = isDbEnumLockedDropdown(field);
  const canAddOptions = canAddDropdownChoices(field);
  const canEditOptionLabels = field.field_type === "DROPDOWN";
  const isEditingAny = editingPart !== null || editingOptionIdx !== null;

  function commitLabel() {
    const clean = labelDraft.trim();
    if (clean && clean !== field.label) {
      onUpdate({ label: clean });
    } else {
      setLabelDraft(field.label);
    }
    setEditingPart(null);
  }

  function commitPlaceholder() {
    const clean = placeholderDraft.trim();
    onUpdate({ placeholder: clean || null });
    setEditingPart(null);
  }

  function commitHelpText() {
    const clean = helpDraft.trim();
    onUpdate({ help_text: clean || null });
    setEditingPart(null);
  }

  function commitDefaultScalar() {
    const trimmed = defaultDraft.trim();
    if (!trimmed) {
      onUpdate({ default_value: null });
    } else if (
      field.field_type === "NUMBER_INT" ||
      field.field_type === "NUMBER_DECIMAL"
    ) {
      const parsed = Number(trimmed);
      onUpdate({ default_value: Number.isNaN(parsed) ? null : parsed });
    } else {
      onUpdate({ default_value: trimmed });
    }
    setEditingPart(null);
  }

  function handleSelectType(nextType: FormFieldInputType) {
    setTypePopoverOpen(false);
    if (!canSwitchType || !allowedTypeSet.has(nextType) || nextType === field.field_type) {
      return;
    }
    if (nextType === "DROPDOWN") {
      const seededOpts: FormFieldOption[] =
        field.options.length > 0
          ? field.options
          : [
              { value: "OPTION_1", label: "Option 1" },
              { value: "OPTION_2", label: "Option 2" },
            ];
      onUpdate({
        field_type: nextType,
        options: seededOpts,
        default_value: seededOpts[0]?.value ?? null,
      });
      return;
    }
    if (nextType === "BOOLEAN") {
      onUpdate({
        field_type: nextType,
        options: [],
        default_value:
          typeof field.default_value === "boolean" ? field.default_value : false,
      });
      return;
    }
    onUpdate({
      field_type: nextType,
      options: [],
    });
  }

  function handleAddOptionInline() {
    if (!canAddOptions) return;
    const raw = newOptionLabel.trim();
    const rawLabels = raw
      ? raw
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean)
      : [`Option ${field.options.length + 1}`];
    if (rawLabels.length === 0) return;

    const existing = new Set(field.options.map((o) => o.value));
    const additions: FormFieldOption[] = [];
    for (const lbl of rawLabels) {
      const baseVal =
        lbl
          .toUpperCase()
          .replace(/[^A-Z0-9]+/g, "_")
          .replace(/^_+|_+$/g, "") ||
        `OPT_${field.options.length + additions.length + 1}`;
      let val = baseVal;
      let suffix = 2;
      while (existing.has(val)) {
        val = `${baseVal}_${suffix}`;
        suffix += 1;
      }
      existing.add(val);
      additions.push({ value: val, label: lbl });
    }
    const nextOptions = [...field.options, ...additions];
    onUpdate({
      options: nextOptions,
      default_value: field.default_value ?? additions[0]?.value ?? null,
    });
    setNewOptionLabel("");
    if (!raw && additions.length === 1) {
      setEditingOptionIdx(nextOptions.length - 1);
      setOptionLabelDraft(additions[0]!.label);
    }
  }

  function commitOptionRename(idx: number) {
    const lbl = optionLabelDraft.trim();
    const target = field.options[idx];
    if (!target || !lbl) {
      setEditingOptionIdx(null);
      return;
    }
    const updated = field.options.map((opt, i) =>
      i === idx ? { ...opt, label: lbl } : opt
    );
    onUpdate({ options: updated });
    setEditingOptionIdx(null);
  }

  function handleRemoveOption(idx: number) {
    const target = field.options[idx];
    if (!target) return;
    const next = field.options.filter((_, i) => i !== idx);
    const nextDefault =
      field.default_value === target.value
        ? next[0]?.value ?? null
        : field.default_value;
    onUpdate({ options: next, default_value: nextDefault });
  }

  function handleApplyPreset(presetId: string) {
    const preset = DROPDOWN_OPTION_PRESETS.find((p) => p.id === presetId);
    if (!preset) return;
    onUpdate({
      options: preset.options.map((o) => ({ ...o })),
      default_value: preset.defaultValue,
    });
  }

  const fieldTypePaletteContent = (
    <VStack gap={2}>
      <VStack gap={0.5}>
        <Text weight="semibold">Choose Input Type</Text>
        {!isCustom && (
          <Text type="supporting" color="secondary">
            Switch between Text, Dropdown choices, Phone, Number, or Date/Time.
          </Text>
        )}
      </VStack>
      {(["TEXT", "NUMBER", "DATETIME", "CHOICE", "MEDIA"] as const).map(
        (grpKey) => {
          const items = allowedTypes.filter((t) => t.group === grpKey);
          if (items.length === 0) return null;
          return (
            <VStack key={grpKey} gap={1}>
              <Text type="supporting" color="secondary">
                {TYPE_GROUP_TITLES[grpKey]}
              </Text>
              <HStack gap={1} wrap="wrap">
                {items.map((opt) => (
                  <Button
                    key={opt.value}
                    size="sm"
                    variant={
                      field.field_type === opt.value ? "primary" : "secondary"
                    }
                    icon={iconForFieldType(opt.value)}
                    label={opt.shortLabel}
                    tooltip={opt.hint}
                    onClick={() => handleSelectType(opt.value)}
                  />
                ))}
              </HStack>
            </VStack>
          );
        }
      )}
    </VStack>
  );

  return (
    <StackItem
      as="div"
      style={{ width: "100%" }}
      onDragOver={(e: DragEvent<HTMLElement>) => {
        e.preventDefault();
        const rect = e.currentTarget.getBoundingClientRect();
        const midY = rect.top + rect.height / 2;
        onDragOverField(e, e.clientY < midY ? "before" : "after");
      }}
      onDrop={(e: DragEvent<HTMLElement>) => {
        const rect = e.currentTarget.getBoundingClientRect();
        const midY = rect.top + rect.height / 2;
        onDropOnField(e, e.clientY < midY ? "before" : "after");
      }}
    >
      <VStack gap={1}>
        {dropIndicator === "before" && (
          <Divider variant="strong" label="Drop field here" />
        )}

        <Card
          padding={3}
          variant={dropIndicator ? "blue" : "default"}
        >
          <VStack gap={2}>
            {/* Top Row: :: Drag Handle + Click-to-Edit Label + Visual Type Button + Mandatory + Actions */}
            <HStack hAlign="between" vAlign="center" gap={2} wrap="wrap">
              <HStack gap={2} vAlign="center" wrap="wrap">
                <StackItem
                  as="div"
                  draggable={!isEditingAny}
                  onDragStart={onDragStartField}
                  onDragEnd={onDragEnd}
                  aria-label={`Drag handle for ${field.label}`}
                  style={{
                    cursor: "grab",
                    display: "inline-flex",
                    alignItems: "center",
                    justifyContent: "center",
                  }}
                >
                  <DragGripIcon width={16} height={16} />
                </StackItem>

                {editingPart === "LABEL" ? (
                  <TextInput
                    label={`Title for ${field.field_key}`}
                    isLabelHidden
                    size="sm"
                    value={labelDraft}
                    onChange={setLabelDraft}
                    onEnter={commitLabel}
                    onBlur={commitLabel}
                    onKeyDown={(e) => {
                      if (e.key === "Escape") {
                        setLabelDraft(field.label);
                        setEditingPart(null);
                      }
                    }}
                    hasAutoFocus
                    width={240}
                  />
                ) : (
                  <Button
                    size="sm"
                    variant="ghost"
                    label={`Edit title for ${field.label}`}
                    tooltip="Click to edit field title inline"
                    onClick={() => {
                      setLabelDraft(field.label);
                      setEditingPart("LABEL");
                    }}
                  >
                    <HStack gap={1.5} vAlign="center">
                      <Text weight="semibold">{field.label}</Text>
                      {field.is_required && <Badge label="Required" variant="blue" />}
                      <EditPencilIcon width={12} height={12} />
                    </HStack>
                  </Button>
                )}

                <Badge
                  label={isCustom ? "Custom" : "Built-In"}
                  variant={isCustom ? "cyan" : "neutral"}
                />
                {field.is_core_locked && (
                  <Badge label="Core Locked" variant="blue" />
                )}
              </HStack>

              <HStack gap={1.5} vAlign="center" wrap="wrap">
                {canSwitchType ? (
                  <>
                    {field.field_type !== "DROPDOWN" &&
                      allowedTypeSet.has("DROPDOWN") && (
                        <Button
                          size="sm"
                          variant="ghost"
                          icon={<ListDropdownIcon width={14} height={14} />}
                          label="To Dropdown"
                          tooltip="Convert this field from Text to a Dropdown list"
                          onClick={() => handleSelectType("DROPDOWN")}
                        />
                      )}
                    <Popover
                      placement="below"
                      alignment="end"
                      width={430}
                      padding={3}
                      label={`Change type for ${field.label}`}
                      isOpen={typePopoverOpen}
                      onOpenChange={setTypePopoverOpen}
                      content={fieldTypePaletteContent}
                    >
                      <Button
                        size="sm"
                        variant="secondary"
                        icon={iconForFieldType(field.field_type)}
                        label={`${typeMeta.shortLabel} ▾`}
                        aria-label={`Field type: ${typeMeta.shortLabel}`}
                        tooltip="Click to change input type (e.g., Text to Dropdown)"
                      />
                    </Popover>
                  </>
                ) : (
                  <Badge
                    variant="info"
                    label={`${typeMeta.shortLabel} (System)`}
                  />
                )}

                <Switch
                  label={field.is_core_locked ? "Mandatory (Core)" : "Mandatory"}
                  value={field.is_required}
                  isDisabled={field.is_core_locked}
                  onChange={(req) => {
                    if (!field.is_core_locked) {
                      onUpdate({ is_required: req });
                    }
                  }}
                />

                <Button
                  size="sm"
                  variant="ghost"
                  icon={<ArrowUpIcon width={14} height={14} />}
                  isIconOnly
                  label={`Move ${field.label} up`}
                  isDisabled={isFirst}
                  onClick={() => onMoveStep(-1)}
                />
                <Button
                  size="sm"
                  variant="ghost"
                  icon={<ArrowDownIcon width={14} height={14} />}
                  isIconOnly
                  label={`Move ${field.label} down`}
                  isDisabled={isLast}
                  onClick={() => onMoveStep(1)}
                />

                <Button
                  size="sm"
                  variant={showAdvanced ? "primary" : "ghost"}
                  label={showAdvanced ? "Hide Rules" : "Rules"}
                  onClick={() => setShowAdvanced((v) => !v)}
                />

                {!field.is_core_locked && (
                  <Button
                    size="sm"
                    variant="destructive"
                    icon={<TrashIcon width={13} height={13} />}
                    isIconOnly
                    label={`Remove ${field.label}`}
                    tooltip={
                      isCustom
                        ? "Remove custom field"
                        : "Hide built-in field (can be restored later)"
                    }
                    onClick={onRemove}
                  />
                )}
              </HStack>
            </HStack>

            {/* Second Row: Click-to-Edit Placeholder Hint (inline!) */}
            <HStack gap={3} vAlign="center" wrap="wrap">
              {editingPart === "PLACEHOLDER" ? (
                <TextInput
                  label={`Placeholder for ${field.label}`}
                  isLabelHidden
                  size="sm"
                  value={placeholderDraft}
                  onChange={setPlaceholderDraft}
                  onEnter={commitPlaceholder}
                  onBlur={commitPlaceholder}
                  onKeyDown={(e) => {
                    if (e.key === "Escape") {
                      setPlaceholderDraft(field.placeholder ?? "");
                      setEditingPart(null);
                    }
                  }}
                  placeholder="Type helpful placeholder shown inside input..."
                  hasAutoFocus
                  width={340}
                />
              ) : (
                <Button
                  size="sm"
                  variant="ghost"
                  icon={<EditPencilIcon width={12} height={12} />}
                  label={
                    field.placeholder
                      ? `Placeholder: "${field.placeholder}"`
                      : "Click to set placeholder hint..."
                  }
                  aria-label={`Edit placeholder for ${field.label}`}
                  onClick={() => {
                    setPlaceholderDraft(field.placeholder ?? "");
                    setEditingPart("PLACEHOLDER");
                  }}
                />
              )}

              {/* Quick inline Default Value for Boolean / Scalar Custom Fields */}
              {isCustom && field.field_type === "BOOLEAN" && (
                <Switch
                  label="Default Checked"
                  value={Boolean(field.default_value)}
                  onChange={(checked) => onUpdate({ default_value: checked })}
                />
              )}

              {canSwitchType &&
                field.field_type !== "DROPDOWN" &&
                field.field_type !== "BOOLEAN" &&
                field.field_type !== "FILE_UPLOAD" &&
                field.field_type !== "CAMERA_CAPTURE" &&
                (editingPart === "DEFAULT" ? (
                  <TextInput
                    label={`Default value for ${field.label}`}
                    isLabelHidden
                    size="sm"
                    value={defaultDraft}
                    onChange={setDefaultDraft}
                    onEnter={commitDefaultScalar}
                    onBlur={commitDefaultScalar}
                    onKeyDown={(e) => {
                      if (e.key === "Escape") {
                        setDefaultDraft(
                          field.default_value !== null &&
                            field.default_value !== undefined
                            ? String(field.default_value)
                            : ""
                        );
                        setEditingPart(null);
                      }
                    }}
                    placeholder="Pre-filled default value..."
                    hasAutoFocus
                    width={220}
                  />
                ) : (
                  <Button
                    size="sm"
                    variant="ghost"
                    label={
                      field.default_value !== null &&
                      field.default_value !== undefined &&
                      String(field.default_value).length > 0
                        ? `Default: ${String(field.default_value)}`
                        : "+ Default value"
                    }
                    onClick={() => setEditingPart("DEFAULT")}
                  />
                ))}
            </HStack>

            {/* Inline Dropdown Options + Default Options Manager */}
            {field.field_type === "DROPDOWN" && (
              <Card padding={2} variant="muted">
                <VStack gap={2}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <HStack gap={1.5} vAlign="center" wrap="wrap">
                      <Text size="sm" weight="semibold">
                        Dropdown Choices ({field.options.length})
                      </Text>
                      {isEnumLocked && (
                        <Badge label="Fixed System Enum Codes" variant="neutral" />
                      )}
                    </HStack>
                    {canAddOptions && (
                      <HStack gap={1} wrap="wrap" vAlign="center">
                        <Text type="supporting" color="secondary">
                          Quick Presets:
                        </Text>
                        {DROPDOWN_OPTION_PRESETS.map((preset) => (
                          <Button
                            key={preset.id}
                            size="sm"
                            variant="ghost"
                            label={preset.label}
                            onClick={() => handleApplyPreset(preset.id)}
                          />
                        ))}
                      </HStack>
                    )}
                  </HStack>

                  {field.options.length > 0 && (
                    <VStack gap={1}>
                      {field.options.map((opt, idx) => {
                        const isDef = field.default_value === opt.value;
                        return (
                          <HStack
                            key={opt.value}
                            hAlign="between"
                            vAlign="center"
                            gap={2}
                            wrap="wrap"
                          >
                            <HStack gap={1.5} vAlign="center">
                              <Badge
                                label={String(idx + 1)}
                                variant="neutral"
                              />
                              {canEditOptionLabels && editingOptionIdx === idx ? (
                                <TextInput
                                  label={`Option ${idx + 1}`}
                                  isLabelHidden
                                  size="sm"
                                  value={optionLabelDraft}
                                  onChange={setOptionLabelDraft}
                                  onEnter={() => commitOptionRename(idx)}
                                  onBlur={() => commitOptionRename(idx)}
                                  onKeyDown={(e) => {
                                    if (e.key === "Escape") {
                                      setEditingOptionIdx(null);
                                    }
                                  }}
                                  hasAutoFocus
                                  width={200}
                                />
                              ) : canEditOptionLabels ? (
                                <Button
                                  size="sm"
                                  variant="ghost"
                                  icon={<EditPencilIcon width={12} height={12} />}
                                  label={opt.label}
                                  onClick={() => {
                                    setOptionLabelDraft(opt.label);
                                    setEditingOptionIdx(idx);
                                  }}
                                />
                              ) : (
                                <Text size="sm" weight="semibold">
                                  {opt.label}
                                </Text>
                              )}
                              <Text type="code" size="xsm" color="secondary">
                                {opt.value}
                              </Text>
                            </HStack>

                            {canEditOptionLabels && (
                              <HStack gap={1} vAlign="center">
                                <Button
                                  size="sm"
                                  variant={isDef ? "primary" : "ghost"}
                                  label={isDef ? "Default Selected" : "Set Default"}
                                  onClick={() =>
                                    onUpdate({
                                      default_value: isDef ? null : opt.value,
                                    })
                                  }
                                />
                                {canAddOptions && field.options.length > 1 && (
                                  <Button
                                    size="sm"
                                    variant="ghost"
                                    icon={<TrashIcon width={12} height={12} />}
                                    isIconOnly
                                    label={`Delete option ${opt.label}`}
                                    onClick={() => handleRemoveOption(idx)}
                                  />
                                )}
                              </HStack>
                            )}
                          </HStack>
                        );
                      })}
                    </VStack>
                  )}

                  {canAddOptions ? (
                    <HStack gap={1.5} vAlign="center" wrap="wrap">
                      <TextInput
                        label="Add Dropdown Option"
                        isLabelHidden
                        size="sm"
                        value={newOptionLabel}
                        onChange={setNewOptionLabel}
                        onEnter={handleAddOptionInline}
                        placeholder="Type new choice (or comma list) & press Enter..."
                        width={280}
                      />
                      <Button
                        size="sm"
                        variant="secondary"
                        icon={<PlusIcon width={13} height={13} />}
                        label="Add Option"
                        onClick={handleAddOptionInline}
                      />
                    </HStack>
                  ) : (
                    <Text type="supporting" color="secondary">
                      Core system category codes cannot add arbitrary values. Click any label above to rename it or set a default; use &quot;To Dropdown&quot; on any Text field or &quot;+ Add Field → Dropdown&quot; below for custom choices.
                    </Text>
                  )}
                </VStack>
              </Card>
            )}

            {/* Expanded Constraints & Help Rule Editor */}
            {showAdvanced && (
              <>
                <Divider />
                <VStack gap={2}>
                  <Grid columns={{ minWidth: 200, max: 3 }} gap={2}>
                    <TextInput
                      label="Helper Text Shown Below Field"
                      size="sm"
                      value={helpDraft}
                      onChange={setHelpDraft}
                      onBlur={commitHelpText}
                      placeholder="Short instructions for operators"
                    />
                    <TextInput
                      label="Field Key (Server Storage)"
                      size="sm"
                      value={field.field_key}
                      isReadOnly
                    />
                    {typeMeta.supportsRegex && (
                      <TextInput
                        label="Regex Pattern (Optional)"
                        size="sm"
                        value={field.regex_pattern ?? ""}
                        onChange={(v) =>
                          onUpdate({ regex_pattern: v.trim() || null })
                        }
                        placeholder="e.g., ^[A-Z0-9-]+$"
                      />
                    )}
                    {typeMeta.supportsRegex && (
                      <NumberInput
                        label="Max Character Length"
                        size="sm"
                        value={field.max_length}
                        onChange={(v) => onUpdate({ max_length: v })}
                        min={1}
                        max={2000}
                        isIntegerOnly
                      />
                    )}
                    {typeMeta.supportsNumericBounds && (
                      <NumberInput
                        label="Minimum Value"
                        size="sm"
                        value={field.min_value}
                        onChange={(v) => onUpdate({ min_value: v })}
                      />
                    )}
                    {typeMeta.supportsNumericBounds && (
                      <NumberInput
                        label="Maximum Value"
                        size="sm"
                        value={field.max_value}
                        onChange={(v) => onUpdate({ max_value: v })}
                      />
                    )}
                  </Grid>
                </VStack>
              </>
            )}
          </VStack>
        </Card>

        {dropIndicator === "after" && (
          <Divider variant="strong" label="Drop field here" />
        )}
      </VStack>
    </StackItem>
  );
}
