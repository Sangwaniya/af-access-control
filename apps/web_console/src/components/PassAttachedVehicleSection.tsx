import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { DateInput } from "@astryxdesign/core/DateInput";
import { Divider } from "@astryxdesign/core/Divider";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Selector } from "@astryxdesign/core/Selector";
import { Switch } from "@astryxdesign/core/Switch";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { TimeInput } from "@astryxdesign/core/TimeInput";
import { VStack } from "@astryxdesign/core/VStack";
import type {
  AttachedVehicleEnrollInput,
  FormTemplateSchemaPayload,
  PlateFormat,
  VehicleCategory,
  VehicleDocKind,
} from "../api/types";
import {
  getBuiltinFieldLabel,
  getBuiltinFieldPlaceholder,
  isBuiltinFieldRequired,
  isBuiltinFieldVisible,
} from "../utils/formTemplates";
import {
  PLATE_FORMAT_LABELS,
  toIsoDateString,
  toIsoTimeString,
  VEHICLE_CATEGORY_LABELS,
} from "../utils/humanLabels";
import { computeMinVehiclePermitDate } from "../utils/vehicleValidity";
import { SchemaAdaptableField } from "./DynamicFormFields";
import { PlusIcon, TrashIcon, VehicleIcon } from "./Icons";

export interface AttachedVehicleDraft {
  localId: string;
  plateNumber: string;
  plateFormat: PlateFormat;
  vehicleCategory: VehicleCategory;
  makeModel: string;
  color: string;
  rfidTagUid: string;
  rcNumber: string;
  rcExpiry: string;
  dlNumber: string;
  dlHolderName: string;
  dlExpiry: string;
  insPolicyNo: string;
  insProvider: string;
  insExpiry: string;
  pucNumber: string;
  pucExpiry: string;
  exemptPuc: boolean;
  exemptInsurance: boolean;
  permitValidFrom: string;
  permitValidFromTime: string;
  permitValidUntil: string;
  permitValidUntilTime: string;
  permitUntilManual: boolean;
}

function addDaysIso(baseIso: string, days: number): string {
  const base = /^\d{4}-\d{2}-\d{2}$/.test(baseIso)
    ? new Date(`${baseIso}T00:00:00Z`)
    : new Date();
  base.setUTCDate(base.getUTCDate() + days);
  return base.toISOString().slice(0, 10);
}

export function createAttachedVehicleDraft(
  permitFromIso: string,
  defaultHolderName = ""
): AttachedVehicleDraft {
  const today = /^\d{4}-\d{2}-\d{2}$/.test(permitFromIso)
    ? permitFromIso
    : new Date().toISOString().slice(0, 10);
  const rcExpiry = addDaysIso(today, 365);
  const dlExpiry = addDaysIso(today, 365);
  const insExpiry = addDaysIso(today, 365);
  const pucExpiry = addDaysIso(today, 180);
  const minPermit = computeMinVehiclePermitDate({
    rcExpiry,
    dlExpiry,
    insuranceExpiry: insExpiry,
    pucExpiry,
    exemptInsurance: false,
    exemptPuc: false,
    fallbackBaseDate: today,
  });

  return {
    localId: `veh-${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
    plateNumber: "",
    plateFormat: "CIVILIAN_HSRP",
    vehicleCategory: "FOUR_WHEELER",
    makeModel: "",
    color: "",
    rfidTagUid: "",
    rcNumber: "",
    rcExpiry,
    dlNumber: "",
    dlHolderName: defaultHolderName,
    dlExpiry,
    insPolicyNo: "",
    insProvider: "",
    insExpiry,
    pucNumber: "",
    pucExpiry,
    exemptPuc: false,
    exemptInsurance: false,
    permitValidFrom: today,
    permitValidFromTime: "00:00",
    permitValidUntil: minPermit.date,
    permitValidUntilTime: "23:59",
    permitUntilManual: false,
  };
}

export function draftsToAttachedVehiclePayload(
  drafts: AttachedVehicleDraft[],
  vehicleTemplateKey?: string | null,
  vehicleSchema?: FormTemplateSchemaPayload | null
): AttachedVehicleEnrollInput[] {
  return drafts.map((d) => {
    const exemptDocs: VehicleDocKind[] = [];
    if (d.vehicleCategory === "MILITARY_SERVICE_VEHICLE") {
      if (d.exemptPuc) exemptDocs.push("PUC");
      if (d.exemptInsurance) exemptDocs.push("INSURANCE");
    }
    return {
      plate_number: d.plateNumber.trim(),
      plate_format: d.plateFormat,
      vehicle_category: d.vehicleCategory,
      make_model: d.makeModel.trim() || "Unspecified",
      color: d.color.trim() || "Unspecified",
      rfid_tag_uid: d.rfidTagUid.trim() || null,
      rc_number: d.rcNumber.trim() || null,
      rc_expiry: isBuiltinFieldVisible(vehicleSchema, "rc_expiry", true)
        ? d.rcExpiry || null
        : null,
      dl_number: d.dlNumber.trim() || null,
      dl_holder_name: d.dlHolderName.trim() || null,
      dl_expiry: isBuiltinFieldVisible(vehicleSchema, "dl_expiry", true)
        ? d.dlExpiry || null
        : null,
      insurance_policy_no: d.insPolicyNo.trim() || null,
      insurance_provider: d.insProvider.trim() || null,
      insurance_expiry: isBuiltinFieldVisible(vehicleSchema, "insurance_expiry", true)
        ? d.insExpiry || null
        : null,
      puc_number: d.pucNumber.trim() || null,
      puc_expiry: isBuiltinFieldVisible(vehicleSchema, "puc_expiry", true)
        ? d.pucExpiry || null
        : null,
      exempt_documents:
        d.vehicleCategory === "MILITARY_SERVICE_VEHICLE" ? exemptDocs : [],
      permit_valid_from: d.permitValidFrom,
      permit_valid_from_time: d.permitValidFromTime || "00:00",
      permit_valid_until: d.permitValidUntil || null,
      permit_valid_until_time: d.permitValidUntilTime || "23:59",
      form_template_key: vehicleTemplateKey ?? null,
      custom_metadata: {},
    };
  });
}

interface PassAttachedVehicleSectionProps {
  isEnabled: boolean;
  onToggleEnabled: (enabled: boolean) => void;
  drafts: AttachedVehicleDraft[];
  onChangeDrafts: (next: AttachedVehicleDraft[]) => void;
  vehicleSchema: FormTemplateSchemaPayload | null;
  passValidFrom: string;
  passHolderName: string;
}

export function PassAttachedVehicleSection({
  isEnabled,
  onToggleEnabled,
  drafts,
  onChangeDrafts,
  vehicleSchema,
  passValidFrom,
  passHolderName,
}: PassAttachedVehicleSectionProps) {
  function updateDraft(localId: string, patch: Partial<AttachedVehicleDraft>) {
    onChangeDrafts(
      drafts.map((item) => {
        if (item.localId !== localId) return item;
        const merged: AttachedVehicleDraft = { ...item, ...patch };
        if (
          patch.permitValidUntil === undefined &&
          !merged.permitUntilManual
        ) {
          const minRes = computeMinVehiclePermitDate({
            rcExpiry: merged.rcExpiry,
            dlExpiry: merged.dlExpiry,
            insuranceExpiry: merged.insExpiry,
            pucExpiry: merged.pucExpiry,
            exemptInsurance:
              merged.vehicleCategory === "MILITARY_SERVICE_VEHICLE" &&
              merged.exemptInsurance,
            exemptPuc:
              merged.vehicleCategory === "MILITARY_SERVICE_VEHICLE" &&
              merged.exemptPuc,
            fallbackBaseDate: merged.permitValidFrom,
          });
          merged.permitValidUntil = minRes.date;
        }
        return merged;
      })
    );
  }

  function handleAddVehicle() {
    onChangeDrafts([
      ...drafts,
      createAttachedVehicleDraft(passValidFrom, passHolderName),
    ]);
  }

  function handleRemoveVehicle(localId: string) {
    const remaining = drafts.filter((d) => d.localId !== localId);
    onChangeDrafts(remaining);
    if (remaining.length === 0) {
      onToggleEnabled(false);
    }
  }

  return (
    <Card padding={4} variant={isEnabled ? "blue" : "default"}>
      <VStack gap={3}>
        <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
          <HStack gap={2} vAlign="center" wrap="wrap">
            <VehicleIcon width={18} height={18} />
            <VStack gap={0}>
              <HStack gap={1.5} vAlign="center" wrap="wrap">
                <Heading level={4}>Vehicle Details (Optional)</Heading>
                <Badge
                  variant={isEnabled ? "green" : "neutral"}
                  label={
                    isEnabled
                      ? `${drafts.length} Vehicle${drafts.length === 1 ? "" : "s"} Attached`
                      : "Register Vehicle With This Pass"
                  }
                />
              </HStack>
              <Text type="supporting" color="secondary">
                Enroll personal or service vehicles directly under this pass. Station permit expiry defaults automatically to the earliest certificate date (RC, DL, Insurance, or PUC).
              </Text>
            </VStack>
          </HStack>

          <HStack gap={2} vAlign="center" wrap="wrap">
            {isEnabled && (
              <Button
                size="sm"
                variant="secondary"
                icon={<PlusIcon width={13} height={13} />}
                label="Add Another Vehicle"
                onClick={handleAddVehicle}
              />
            )}
            <Switch
              label="Attach Vehicle"
              value={isEnabled}
              onChange={(checked) => {
                onToggleEnabled(checked);
                if (checked && drafts.length === 0) {
                  onChangeDrafts([
                    createAttachedVehicleDraft(passValidFrom, passHolderName),
                  ]);
                }
              }}
            />
          </HStack>
        </HStack>

        {isEnabled && (
          <VStack gap={3}>
            {drafts.map((d, idx) => {
              const minPermit = computeMinVehiclePermitDate({
                rcExpiry: d.rcExpiry,
                dlExpiry: d.dlExpiry,
                insuranceExpiry: d.insExpiry,
                pucExpiry: d.pucExpiry,
                exemptInsurance:
                  d.vehicleCategory === "MILITARY_SERVICE_VEHICLE" &&
                  d.exemptInsurance,
                exemptPuc:
                  d.vehicleCategory === "MILITARY_SERVICE_VEHICLE" && d.exemptPuc,
                fallbackBaseDate: d.permitValidFrom,
              });
              return (
                <Card key={d.localId} padding={3} variant="default">
                  <VStack gap={3}>
                    <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                      <HStack gap={1.5} vAlign="center" wrap="wrap">
                        <Badge
                          variant="blue"
                          label={`Vehicle #${idx + 1}${
                            d.plateNumber.trim()
                              ? ` · ${d.plateNumber.trim().toUpperCase()}`
                              : ""
                          }`}
                        />
                        {minPermit.sourceLabel && (
                          <Badge
                            variant={d.permitUntilManual ? "neutral" : "cyan"}
                            label={
                              d.permitUntilManual
                                ? `Manual Override (Earliest Cert: ${minPermit.date})`
                                : `Auto Min Expiry: ${minPermit.date} (${minPermit.sourceLabel})`
                            }
                          />
                        )}
                      </HStack>

                      <HStack gap={1.5} vAlign="center">
                        {d.permitUntilManual && (
                          <Button
                            size="sm"
                            variant="ghost"
                            label="Reset to Earliest Cert"
                            onClick={() =>
                              updateDraft(d.localId, {
                                permitUntilManual: false,
                                permitValidUntil: minPermit.date,
                              })
                            }
                          />
                        )}
                        <Button
                          size="sm"
                          variant="destructive"
                          icon={<TrashIcon width={13} height={13} />}
                          label="Remove Vehicle"
                          onClick={() => handleRemoveVehicle(d.localId)}
                        />
                      </HStack>
                    </HStack>

                    <Grid columns={{ minWidth: 220, max: 3 }} gap={2}>
                      <TextInput
                        label={getBuiltinFieldLabel(
                          vehicleSchema,
                          "plate_number",
                          "License Plate Number"
                        )}
                        value={d.plateNumber}
                        onChange={(v) =>
                          updateDraft(d.localId, { plateNumber: v })
                        }
                        isRequired
                        placeholder={
                          getBuiltinFieldPlaceholder(
                            vehicleSchema,
                            "plate_number",
                            "e.g., TN37AF4301, 24BH1234AB, ↑22D123456A"
                          ) ?? "e.g., TN37AF4301"
                        }
                      />
                      <Selector
                        placement="below"
                        label={getBuiltinFieldLabel(
                          vehicleSchema,
                          "vehicle_category",
                          "Vehicle Category"
                        )}
                        value={d.vehicleCategory}
                        onChange={(v) => {
                          const cat = v as VehicleCategory;
                          updateDraft(d.localId, {
                            vehicleCategory: cat,
                            plateFormat:
                              cat === "MILITARY_SERVICE_VEHICLE"
                                ? "MILITARY_BROAD_ARROW"
                                : "CIVILIAN_HSRP",
                            exemptPuc: cat === "MILITARY_SERVICE_VEHICLE",
                            exemptInsurance: cat === "MILITARY_SERVICE_VEHICLE",
                          });
                        }}
                        options={(
                          Object.keys(VEHICLE_CATEGORY_LABELS) as VehicleCategory[]
                        ).map((vc) => ({
                          label: VEHICLE_CATEGORY_LABELS[vc],
                          value: vc,
                        }))}
                      />
                      <Selector
                        placement="below"
                        label={getBuiltinFieldLabel(
                          vehicleSchema,
                          "plate_format",
                          "Plate Format"
                        )}
                        value={d.plateFormat}
                        onChange={(v) =>
                          updateDraft(d.localId, { plateFormat: v as PlateFormat })
                        }
                        options={(Object.keys(PLATE_FORMAT_LABELS) as PlateFormat[]).map(
                          (pf) => ({
                            label: PLATE_FORMAT_LABELS[pf],
                            value: pf,
                          })
                        )}
                      />
                      <SchemaAdaptableField
                        schema={vehicleSchema}
                        fieldKey="make_model"
                        fallbackLabel="Make & Model"
                        fallbackPlaceholder="e.g., Maruti Brezza, Honda Activa"
                        fallbackRequired={false}
                        value={d.makeModel}
                        onChange={(v) => updateDraft(d.localId, { makeModel: v })}
                      />
                      <SchemaAdaptableField
                        schema={vehicleSchema}
                        fieldKey="color"
                        fallbackLabel="Vehicle Color"
                        fallbackPlaceholder="e.g., Silver, Olive Green"
                        fallbackRequired={false}
                        value={d.color}
                        onChange={(v) => updateDraft(d.localId, { color: v })}
                      />
                      <SchemaAdaptableField
                        schema={vehicleSchema}
                        fieldKey="rfid_tag_uid"
                        fallbackLabel="Windshield / Underbody RFID UID"
                        fallbackPlaceholder="Optional UHF tag UID"
                        value={d.rfidTagUid}
                        onChange={(v) =>
                          updateDraft(d.localId, { rfidTagUid: v })
                        }
                      />
                    </Grid>

                    {d.vehicleCategory === "MILITARY_SERVICE_VEHICLE" && (
                      <HStack gap={3} wrap="wrap">
                        <CheckboxInput
                          label="Exempt PUC (Military Service)"
                          value={d.exemptPuc}
                          onChange={(v) =>
                            updateDraft(d.localId, { exemptPuc: v })
                          }
                        />
                        <CheckboxInput
                          label="Exempt Commercial Insurance (Military Service)"
                          value={d.exemptInsurance}
                          onChange={(v) =>
                            updateDraft(d.localId, { exemptInsurance: v })
                          }
                        />
                      </HStack>
                    )}

                    <Divider />

                    <Grid columns={{ minWidth: 210, max: 3 }} gap={2}>
                      <SchemaAdaptableField
                        schema={vehicleSchema}
                        fieldKey="rc_number"
                        fallbackLabel="RC Number"
                        fallbackPlaceholder="Registration certificate no"
                        value={d.rcNumber}
                        onChange={(v) => updateDraft(d.localId, { rcNumber: v })}
                      />
                      {isBuiltinFieldVisible(vehicleSchema, "rc_expiry", true) && (
                        <DateInput
                          label={getBuiltinFieldLabel(
                            vehicleSchema,
                            "rc_expiry",
                            "RC Valid Until"
                          )}
                          value={toIsoDateString(d.rcExpiry)}
                          onChange={(v) =>
                            v && updateDraft(d.localId, { rcExpiry: v })
                          }
                          format="system_date"
                          presentation="native"
                        />
                      )}
                      <SchemaAdaptableField
                        schema={vehicleSchema}
                        fieldKey="dl_number"
                        fallbackLabel="Driving Licence No"
                        value={d.dlNumber}
                        onChange={(v) => updateDraft(d.localId, { dlNumber: v })}
                      />
                      <SchemaAdaptableField
                        schema={vehicleSchema}
                        fieldKey="dl_holder_name"
                        fallbackLabel="Driver / DL Holder Name"
                        value={d.dlHolderName}
                        onChange={(v) =>
                          updateDraft(d.localId, { dlHolderName: v })
                        }
                      />
                      {isBuiltinFieldVisible(vehicleSchema, "dl_expiry", true) && (
                        <DateInput
                          label={getBuiltinFieldLabel(
                            vehicleSchema,
                            "dl_expiry",
                            "DL Valid Until"
                          )}
                          value={toIsoDateString(d.dlExpiry)}
                          onChange={(v) =>
                            v && updateDraft(d.localId, { dlExpiry: v })
                          }
                          format="system_date"
                          presentation="native"
                        />
                      )}
                      <SchemaAdaptableField
                        schema={vehicleSchema}
                        fieldKey="insurance_policy_no"
                        fallbackLabel="Insurance Policy No"
                        value={d.insPolicyNo}
                        onChange={(v) =>
                          updateDraft(d.localId, { insPolicyNo: v })
                        }
                      />
                      <SchemaAdaptableField
                        schema={vehicleSchema}
                        fieldKey="insurance_provider"
                        fallbackLabel="Insurance Provider"
                        value={d.insProvider}
                        onChange={(v) =>
                          updateDraft(d.localId, { insProvider: v })
                        }
                      />
                      {isBuiltinFieldVisible(
                        vehicleSchema,
                        "insurance_expiry",
                        true
                      ) && (
                        <DateInput
                          label={getBuiltinFieldLabel(
                            vehicleSchema,
                            "insurance_expiry",
                            "Insurance Valid Until"
                          )}
                          value={toIsoDateString(d.insExpiry)}
                          onChange={(v) =>
                            v && updateDraft(d.localId, { insExpiry: v })
                          }
                          format="system_date"
                          presentation="native"
                          isDisabled={
                            d.vehicleCategory === "MILITARY_SERVICE_VEHICLE" &&
                            d.exemptInsurance
                          }
                        />
                      )}
                      <SchemaAdaptableField
                        schema={vehicleSchema}
                        fieldKey="puc_number"
                        fallbackLabel="PUC Certificate No"
                        value={d.pucNumber}
                        onChange={(v) => updateDraft(d.localId, { pucNumber: v })}
                      />
                      {isBuiltinFieldVisible(vehicleSchema, "puc_expiry", true) && (
                        <DateInput
                          label={getBuiltinFieldLabel(
                            vehicleSchema,
                            "puc_expiry",
                            "PUC Valid Until"
                          )}
                          value={toIsoDateString(d.pucExpiry)}
                          onChange={(v) =>
                            v && updateDraft(d.localId, { pucExpiry: v })
                          }
                          format="system_date"
                          presentation="native"
                          isDisabled={
                            d.vehicleCategory === "MILITARY_SERVICE_VEHICLE" &&
                            d.exemptPuc
                          }
                        />
                      )}
                    </Grid>

                    <Divider />

                    <Grid columns={{ minWidth: 190, max: 4 }} gap={2}>
                      <DateInput
                        label={getBuiltinFieldLabel(
                          vehicleSchema,
                          "permit_valid_from",
                          "Permit Valid From"
                        )}
                        value={toIsoDateString(d.permitValidFrom)}
                        onChange={(v) =>
                          v && updateDraft(d.localId, { permitValidFrom: v })
                        }
                        format="system_date"
                        presentation="native"
                        isRequired
                      />
                      <TimeInput
                        label="Permit From Time (24H)"
                        hourFormat="24h"
                        presentation="native"
                        value={toIsoTimeString(d.permitValidFromTime, "00:00")}
                        onChange={(v) =>
                          updateDraft(d.localId, {
                            permitValidFromTime: v ?? "00:00",
                          })
                        }
                        isRequired
                      />
                      <DateInput
                        label={getBuiltinFieldLabel(
                          vehicleSchema,
                          "permit_valid_until",
                          "Permit Valid Until (Min Cert)"
                        )}
                        description={
                          isBuiltinFieldRequired(
                            vehicleSchema,
                            "permit_valid_until",
                            true
                          ) && minPermit.sourceLabel
                            ? `Auto min: ${minPermit.sourceLabel}`
                            : undefined
                        }
                        value={toIsoDateString(d.permitValidUntil)}
                        onChange={(v) =>
                          v &&
                          updateDraft(d.localId, {
                            permitValidUntil: v,
                            permitUntilManual: true,
                          })
                        }
                        format="system_date"
                        presentation="native"
                        isRequired
                      />
                      <TimeInput
                        label="Permit Until Time (24H)"
                        hourFormat="24h"
                        presentation="native"
                        value={toIsoTimeString(d.permitValidUntilTime, "23:59")}
                        onChange={(v) =>
                          updateDraft(d.localId, {
                            permitValidUntilTime: v ?? "23:59",
                          })
                        }
                        isRequired
                      />
                    </Grid>
                  </VStack>
                </Card>
              );
            })}
          </VStack>
        )}
      </VStack>
    </Card>
  );
}
