import { useEffect, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { DateInput } from "@astryxdesign/core/DateInput";
import { Divider } from "@astryxdesign/core/Divider";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Selector } from "@astryxdesign/core/Selector";
import { Switch } from "@astryxdesign/core/Switch";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { Time24Input } from "./Time24Input";
import type {
  IdentityDetailResponse,
  IdentityUpdateRequest,
  LinkSpouseRequest,
  PoliceVerificationStatus,
  ResidencyType,
} from "../api/types";
import {
  PV_STATUS_LABELS,
  RESIDENCY_LABELS,
  toIsoDateString,
  toIsoTimeString,
} from "../utils/humanLabels";
import { IdentityPickerField } from "./IdentityPickerField";

interface IdentityProfileEditCardProps {
  person: IdentityDetailResponse;
  token: string;
  onCancel: () => void;
  onRequestSave: (payload: IdentityUpdateRequest) => void;
  onRequestSpouseLink: (req: LinkSpouseRequest) => void;
}

export function IdentityProfileEditCard({
  person,
  token,
  onCancel,
  onRequestSave,
  onRequestSpouseLink,
}: IdentityProfileEditCardProps) {
  const [fullName, setFullName] = useState(person.full_name);
  const [rankOrTitle, setRankOrTitle] = useState(person.rank_or_title ?? "");
  const [unitOrOrg, setUnitOrOrg] = useState(person.unit_or_org ?? "");
  const [tradeOrBranch, setTradeOrBranch] = useState(
    person.trade_or_branch ?? ""
  );
  const [serviceNo, setServiceNo] = useState(person.service_or_emp_no ?? "");
  const [residencyType, setResidencyType] = useState<ResidencyType>(
    person.residency_type
  );
  const [quarterOrAddress, setQuarterOrAddress] = useState(
    person.quarter_or_address ?? ""
  );
  const [phone, setPhone] = useState(person.phone ?? "");
  const [rfidCardNo, setRfidCardNo] = useState(person.rfid_card_no ?? "");
  const [isGovtEmployee, setIsGovtEmployee] = useState(person.is_govt_employee);
  const [govIdVerified, setGovIdVerified] = useState(
    person.gov_id_verified_offline
  );
  const [govIdType, setGovIdType] = useState(person.gov_id_type ?? "");
  const [idCardMasked, setIdCardMasked] = useState(
    person.id_card_number_masked ?? ""
  );
  const [fatherName, setFatherName] = useState(person.father_name ?? "");
  const [gender, setGender] = useState(person.gender ?? "");
  const [dateOfBirth, setDateOfBirth] = useState(person.date_of_birth ?? "");
  const [heightCm, setHeightCm] = useState(
    person.height_cm !== null && person.height_cm !== undefined
      ? String(person.height_cm)
      : ""
  );
  const [eyeColor, setEyeColor] = useState(person.eye_color ?? "");
  const [hairColor, setHairColor] = useState(person.hair_color ?? "");
  const [vim, setVim] = useState(person.visible_identification_mark ?? "");
  const [workType, setWorkType] = useState(person.work_type ?? "");
  const [workPlace, setWorkPlace] = useState(person.work_place ?? "");
  const [purposeOrPlace, setPurposeOrPlace] = useState(
    person.purpose_or_place ?? ""
  );
  const [pvStatus, setPvStatus] = useState<PoliceVerificationStatus>(
    person.pv_status
  );
  const [pvReferenceNo, setPvReferenceNo] = useState(
    person.pv_reference_no ?? ""
  );
  const [pvReferenceDate, setPvReferenceDate] = useState(
    person.pv_reference_date ?? ""
  );
  const [pvValidUntil, setPvValidUntil] = useState(person.pv_valid_until ?? "");
  const [validFrom, setValidFrom] = useState(person.valid_from);
  const [validFromTime, setValidFromTime] = useState(person.valid_from_time ?? "00:00");
  const [validUntil, setValidUntil] = useState(person.valid_until);
  const [validUntilTime, setValidUntilTime] = useState(person.valid_until_time ?? "23:59");

  const [spouseId, setSpouseId] = useState("");
  const [pickedSpouse, setPickedSpouse] =
    useState<IdentityDetailResponse | null>(null);
  const [spouseQuarter, setSpouseQuarter] = useState(
    person.quarter_or_address ?? ""
  );

  useEffect(() => {
    setFullName(person.full_name);
    setRankOrTitle(person.rank_or_title ?? "");
    setUnitOrOrg(person.unit_or_org ?? "");
    setTradeOrBranch(person.trade_or_branch ?? "");
    setServiceNo(person.service_or_emp_no ?? "");
    setResidencyType(person.residency_type);
    setQuarterOrAddress(person.quarter_or_address ?? "");
    setPhone(person.phone ?? "");
    setRfidCardNo(person.rfid_card_no ?? "");
    setIsGovtEmployee(person.is_govt_employee);
    setGovIdVerified(person.gov_id_verified_offline);
    setGovIdType(person.gov_id_type ?? "");
    setIdCardMasked(person.id_card_number_masked ?? "");
    setFatherName(person.father_name ?? "");
    setGender(person.gender ?? "");
    setDateOfBirth(person.date_of_birth ?? "");
    setHeightCm(
      person.height_cm !== null && person.height_cm !== undefined
        ? String(person.height_cm)
        : ""
    );
    setEyeColor(person.eye_color ?? "");
    setHairColor(person.hair_color ?? "");
    setVim(person.visible_identification_mark ?? "");
    setWorkType(person.work_type ?? "");
    setWorkPlace(person.work_place ?? "");
    setPurposeOrPlace(person.purpose_or_place ?? "");
    setPvStatus(person.pv_status);
    setPvReferenceNo(person.pv_reference_no ?? "");
    setPvReferenceDate(person.pv_reference_date ?? "");
    setPvValidUntil(person.pv_valid_until ?? "");
    setValidFrom(person.valid_from);
    setValidFromTime(person.valid_from_time ?? "00:00");
    setValidUntil(person.valid_until);
    setValidUntilTime(person.valid_until_time ?? "23:59");
    setSpouseId("");
    setPickedSpouse(null);
    setSpouseQuarter(person.quarter_or_address ?? "");
  }, [person]);

  function handleSaveClick() {
    if (!fullName.trim()) {
      return;
    }
    const payload: IdentityUpdateRequest = {
      full_name: fullName.trim(),
      rank_or_title: rankOrTitle.trim() || null,
      unit_or_org: unitOrOrg.trim() || null,
      trade_or_branch: tradeOrBranch.trim() || null,
      service_or_emp_no: serviceNo.trim() || null,
      residency_type: residencyType,
      quarter_or_address: quarterOrAddress.trim() || null,
      phone: phone.trim() || null,
      rfid_card_no: rfidCardNo.trim() || null,
      is_govt_employee: isGovtEmployee,
      gov_id_verified_offline: govIdVerified,
      gov_id_type: govIdType.trim() || null,
      id_card_number_masked: idCardMasked.trim() || null,
      father_name: fatherName.trim() || null,
      gender: gender.trim() || null,
      date_of_birth: dateOfBirth.trim() || null,
      height_cm: heightCm.trim() ? Number(heightCm) : null,
      eye_color: eyeColor.trim() || null,
      hair_color: hairColor.trim() || null,
      visible_identification_mark: vim.trim() || null,
      work_type: workType.trim() || null,
      work_place: workPlace.trim() || null,
      purpose_or_place: purposeOrPlace.trim() || null,
      pv_status: pvStatus,
      pv_reference_no: pvReferenceNo.trim() || null,
      pv_reference_date: pvReferenceDate.trim() || null,
      pv_valid_until:
        pvStatus === "NOT_REQUIRED" ? null : pvValidUntil.trim() || null,
      valid_from: validFrom,
      valid_from_time: validFromTime || "00:00",
      valid_until: validUntil,
      valid_until_time: validUntilTime || "23:59",
    };
    onRequestSave(payload);
  }

  return (
    <Card padding={3} variant="blue">
      <VStack gap={3}>
        <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
          <Heading level={4}>Edit Identity Details (Biometric Sealed)</Heading>
          <HStack gap={1} wrap="wrap">
            <Badge
              variant="neutral"
              label={`UUID Locked: ${person.id.slice(0, 8)}…`}
            />
            <Badge
              variant="neutral"
              label={`Pass Code Locked: ${person.display_pass_code}`}
            />
          </HStack>
        </HStack>

        <Text type="supporting" color="secondary">
          System UUID, Pass Code, and hardware FRT PIN stay fixed; demographic, contact, PV, and validity changes sync automatically to FRT terminals.
        </Text>

        <Grid columns={{ minWidth: 200, max: 2 }} gap={2}>
          <TextInput
            label="Edit Full Legal Name"
            value={fullName}
            onChange={setFullName}
            isRequired
          />
          <TextInput
            label="Edit Rank / Designation"
            value={rankOrTitle}
            onChange={setRankOrTitle}
            isOptional
          />
          <TextInput
            label="Edit Unit / Firm"
            value={unitOrOrg}
            onChange={setUnitOrOrg}
            isOptional
          />
          <TextInput
            label="Edit Trade / Branch"
            value={tradeOrBranch}
            onChange={setTradeOrBranch}
            isOptional
          />
          <TextInput
            label="Edit Service / Emp Ref No"
            value={serviceNo}
            onChange={setServiceNo}
            isOptional
          />
          <Selector
            placement="below"
            label="Edit Residency Classification"
            value={residencyType}
            onChange={(v) => setResidencyType(v as ResidencyType)}
            options={(Object.keys(RESIDENCY_LABELS) as ResidencyType[]).map(
              (rt) => ({
                label: RESIDENCY_LABELS[rt],
                value: rt,
              })
            )}
          />
          <TextInput
            label="Edit Quarter / Permanent Address"
            value={quarterOrAddress}
            onChange={setQuarterOrAddress}
            isOptional
          />
          <TextInput
            label="Edit Contact Phone"
            value={phone}
            onChange={setPhone}
            isOptional
          />
          <TextInput
            label="Edit Assigned RFID Token"
            value={rfidCardNo}
            onChange={setRfidCardNo}
            isOptional
          />
          <Selector
            placement="below"
            label="Edit Checked Document Label"
            hasClear
            value={govIdType || null}
            onChange={(v) => setGovIdType(v ?? "")}
            options={[
              { value: "Official ID Card", label: "Official ID Card" },
              { value: "Aadhaar Card", label: "Aadhaar Card (Last 4 Stored)" },
              { value: "PAN / Driving Licence", label: "PAN / Driving Licence" },
              { value: "Service / ECHS Card", label: "Service / ECHS Card" },
              { value: "Passport / Voter ID", label: "Passport / Voter ID" },
              { value: "Other Document", label: "Other Document" },
            ]}
          />
          <TextInput
            label="Edit ID Reference (Aadhaar auto-masked)"
            value={idCardMasked}
            onChange={setIdCardMasked}
            isOptional
          />
          <TextInput
            label="Edit Father / Spouse Name"
            value={fatherName}
            onChange={setFatherName}
            isOptional
          />
          <Selector
            placement="below"
            label="Edit Gender"
            hasClear
            value={gender || null}
            onChange={(v) => setGender(v ?? "")}
            options={[
              { value: "Male", label: "Male" },
              { value: "Female", label: "Female" },
              { value: "Other", label: "Other" },
            ]}
          />
          <DateInput
            label="Edit Date of Birth"
            format="system_date"
            presentation="native"
            value={dateOfBirth ? toIsoDateString(dateOfBirth) : undefined}
            onChange={(v) => setDateOfBirth(v ?? "")}
            hasClear
            isOptional
          />
          <TextInput
            label="Edit Height (cm)"
            value={heightCm}
            onChange={setHeightCm}
            isOptional
          />
          <TextInput
            label="Edit Eye Color"
            value={eyeColor}
            onChange={setEyeColor}
            isOptional
          />
          <TextInput
            label="Edit Hair Color"
            value={hairColor}
            onChange={setHairColor}
            isOptional
          />
          <TextInput
            label="Edit Visible Identification Mark"
            value={vim}
            onChange={setVim}
            isOptional
          />
          <TextInput
            label="Edit Work Type / Occupation"
            value={workType}
            onChange={setWorkType}
            isOptional
          />
          <TextInput
            label="Edit Work Place"
            value={workPlace}
            onChange={setWorkPlace}
            isOptional
          />
          <TextInput
            label="Edit Purpose / Place of Visit"
            value={purposeOrPlace}
            onChange={setPurposeOrPlace}
            isOptional
          />
          <Selector
            placement="below"
            label="Edit Police Verification Status"
            value={pvStatus}
            onChange={(v) => setPvStatus(v as PoliceVerificationStatus)}
            options={(
              Object.keys(PV_STATUS_LABELS) as PoliceVerificationStatus[]
            ).map((k) => ({
              label: PV_STATUS_LABELS[k],
              value: k,
            }))}
          />
          <TextInput
            label="Edit PV File Reference"
            value={pvReferenceNo}
            onChange={setPvReferenceNo}
            isOptional
          />
          <DateInput
            label="Edit PV Reference Date"
            format="system_date"
            presentation="native"
            value={pvReferenceDate ? toIsoDateString(pvReferenceDate) : undefined}
            onChange={(v) => setPvReferenceDate(v ?? "")}
            hasClear
            isDisabled={pvStatus === "NOT_REQUIRED"}
          />
          <DateInput
            label="Edit PV Valid Until"
            format="system_date"
            presentation="native"
            value={toIsoDateString(pvValidUntil || person.valid_until)}
            onChange={(v) => setPvValidUntil(v ?? "")}
            isDisabled={pvStatus === "NOT_REQUIRED"}
          />
          <DateInput
            label="Edit Valid From"
            format="system_date"
            presentation="native"
            value={toIsoDateString(validFrom)}
            onChange={(v) => v && setValidFrom(v)}
          />
          <Time24Input
            label="Edit From Time (24H)"
            value={toIsoTimeString(validFromTime, "00:00")}
            onChange={(v) => setValidFromTime(v ?? "00:00")}
          />
          <DateInput
            label="Edit Valid Until"
            format="system_date"
            presentation="native"
            value={toIsoDateString(validUntil)}
            onChange={(v) => v && setValidUntil(v)}
          />
          <Time24Input
            label="Edit Until Time (24H)"
            value={toIsoTimeString(validUntilTime, "23:59")}
            onChange={(v) => setValidUntilTime(v ?? "23:59")}
          />
        </Grid>

        <HStack gap={3} wrap="wrap">
          <Switch
            label="Government-Employed Spouse / Personnel"
            value={isGovtEmployee}
            onChange={setIsGovtEmployee}
          />
          <Switch
            label="Offline Govt ID Visually Checked"
            value={govIdVerified}
            onChange={setGovIdVerified}
          />
        </HStack>

        <HStack hAlign="end" gap={2}>
          <Button variant="ghost" size="sm" label="Cancel Edit" onClick={onCancel} />
          <Button
            variant="primary"
            size="sm"
            label="Save Profile Edits (Biometric Seal)"
            isDisabled={!fullName.trim()}
            onClick={handleSaveClick}
          />
        </HStack>

        <Divider />

        <VStack gap={2}>
          <Heading level={5}>
            Link Mutual Government-Employed Spouse (Symmetric)
          </Heading>
          <Text type="supporting" color="secondary">
            Link another enrolled Station Personnel or Family pass symmetrically so viewing either spouse displays both profiles.
          </Text>
          <IdentityPickerField
            searchFirstMode
            label="Search Enrolled Spouse by ID / Name"
            value={spouseId}
            selectedIdentity={pickedSpouse}
            onChange={(val, picked) => {
              setSpouseId(val);
              setPickedSpouse(picked ?? null);
              if (picked?.quarter_or_address && !spouseQuarter) {
                setSpouseQuarter(picked.quarter_or_address);
              }
            }}
            token={token}
            placeholder="Service / Pass Code or Spouse Name..."
          />
          <HStack gap={2} vAlign="end" wrap="wrap">
            <TextInput
              label="Shared Station Quarter (Optional)"
              value={spouseQuarter}
              onChange={setSpouseQuarter}
              isOptional
              placeholder="e.g., Qtr 14-B"
            />
            <Button
              variant="secondary"
              size="sm"
              label="Seal & Link Mutual Spouse"
              isDisabled={!spouseId.trim() || spouseId.trim() === person.id}
              onClick={() =>
                onRequestSpouseLink({
                  spouse_identity_id: spouseId.trim(),
                  quarter_no: spouseQuarter.trim() || null,
                  relationship_label: "GOVERNMENT_SPOUSE",
                })
              }
            />
          </HStack>
        </VStack>
      </VStack>
    </Card>
  );
}
