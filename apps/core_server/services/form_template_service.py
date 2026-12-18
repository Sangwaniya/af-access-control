"""Dynamic Form Builder template management, field validation, and encrypted attachments."""

from __future__ import annotations

import base64
import hashlib
import re
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.logging_guard import scrub_value
from core_server.models.form_template import (
    DynamicFormTemplate,
    DynamicFormTemplateVersion,
    FormFieldAttachment,
)
from core_server.models.pass_card_template import StationSponsorTypeEntry, StationUnitEntry
from core_server.security.auth_rbac import OperatorPrincipal
from core_server.security.crypto_vault import CryptoVault
from core_server.services.audit_service import AuditService
from core_server.services.policy_governance_service import STATION_GATES
from shared_contracts.enums import (
    EnrollmentModule,
    FormFieldInputType,
    FormFieldSource,
    FormTargetScope,
    PoliceVerificationStatus,
    ResidencyType,
    SecurityZone,
    SponsorType,
    StationCategory,
    SystemRole,
    VehicleCategory,
)
from shared_contracts.schemas import (
    DEFAULT_INDIAN_MILITARY_PLATE_REGEX,
    FormAttachmentSummaryResponse,
    FormAttachmentUploadRequest,
    FormConfigBundleExport,
    FormConfigBundleItem,
    FormConfigRestoreRequest,
    FormConfigRestoreResponse,
    FormFieldConfig,
    FormFieldOption,
    FormSectionConfig,
    FormTemplateCreateRequest,
    FormTemplateDeleteResponse,
    FormTemplateResponse,
    FormTemplateSchemaPayload,
    FormTemplateUpdateRequest,
    FormTemplateVersionResponse,
    StationSponsorTypeCreateRequest,
    StationSponsorTypeResponse,
    StationSponsorTypeUpdateRequest,
    StationUnitCreateRequest,
    StationUnitResponse,
    normalize_sponsor_code,
)

_ALPHABETIC_RE = re.compile(r"^[A-Za-z][A-Za-z\s.'-]*$")
_ALPHANUMERIC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9\s/_.-]*$")
_PHONE_DIGITS_RE = re.compile(r"^[0-9+\-\s()]{7,20}$")
_SENSITIVE_WORDS = ("aadhaar", "aadhar", "uidai", "rrn", "mynumber", "my_number")

_MODULE_TO_TARGET: dict[EnrollmentModule, FormTargetScope] = {
    EnrollmentModule.MASTER_PERSONNEL: FormTargetScope.PASS_MASTER_PERSONNEL,
    EnrollmentModule.DEPENDENT_FAMILY: FormTargetScope.PASS_DEPENDENT_FAMILY,
    EnrollmentModule.DOMESTIC_AND_GUEST: FormTargetScope.PASS_DOMESTIC_AND_GUEST,
    EnrollmentModule.CONTRACTOR_INSTITUTIONAL: FormTargetScope.PASS_CONTRACTOR_INSTITUTIONAL,
    EnrollmentModule.SCHOOL_AND_VETERAN: FormTargetScope.PASS_SCHOOL_AND_VETERAN,
}

_TARGET_TO_MODULE: dict[FormTargetScope, EnrollmentModule] = {
    v: k for k, v in _MODULE_TO_TARGET.items()
}


class FormTemplateNotFoundError(LookupError):
    """Raised when a requested form template or attachment does not exist."""


class FormTemplateConflictError(ValueError):
    """Raised on duplicate template keys or deleting protected built-in templates."""


class FormTemplateValidationError(ValueError):
    """Raised when dynamic form field configuration or submitted values fail validation."""


def target_scope_for_module(module: EnrollmentModule) -> FormTargetScope:
    """Map an EnrollmentModule to its canonical FormTargetScope."""
    return _MODULE_TO_TARGET[module]


def module_for_target_scope(target: FormTargetScope) -> EnrollmentModule | None:
    """Return the EnrollmentModule corresponding to a pass target scope, or None."""
    return _TARGET_TO_MODULE.get(target)


_CUSTOMIZABLE_BUILTIN_KEYS = frozenset(
    {
        "full_name",
        "visitor_full_name",
        "rank_or_title",
        "unit_or_org",
        "trade_or_branch",
        "quarter_or_address",
        "gov_id_type",
        "pv_reference_no",
        "rfid_card_no",
        "quarter_no",
        "echs_or_ppo_no",
        "student_roll",
        "student_class_section",
        "school_code",
        "make_model",
        "color",
        "insurance_provider",
        "insurance_policy_no",
        "rc_number",
        "dl_number",
        "dl_holder_name",
        "puc_number",
        "rfid_tag_uid",
        "visitor_phone",
        "locality_summary",
        "host_quarter_or_unit",
        "purpose_of_visit",
        "rank",
        "father_name",
        "gender",
        "id_card_number_masked",
        "date_of_birth",
        "height_cm",
        "eye_color",
        "hair_color",
        "visible_identification_mark",
        "work_type",
        "work_place",
        "purpose_or_place",
        "pv_reference_date",
        "valid_from_time",
        "valid_until_time",
        "visitor_gender",
        "permanent_address",
        "visit_kind",
        "place_of_visit",
        "nationality",
        "remarks",
    }
)


def _should_validate_builtin_field_value(fld: FormFieldConfig, val: Any) -> bool:
    if isinstance(val, bool):
        return False
    if fld.field_type in {FormFieldInputType.ALPHABETIC, FormFieldInputType.PHONE}:
        return isinstance(val, str)
    if fld.field_key in _CUSTOMIZABLE_BUILTIN_KEYS and fld.field_type in {
        FormFieldInputType.ALPHANUMERIC,
        FormFieldInputType.DROPDOWN,
        FormFieldInputType.TIME,
        FormFieldInputType.DATETIME,
        FormFieldInputType.DATE,
        FormFieldInputType.TEXT,
        FormFieldInputType.NUMBER_INT,
        FormFieldInputType.NUMBER_DECIMAL,
    }:
        return True
    return False


def _opt(value: str, label: str) -> FormFieldOption:
    return FormFieldOption(value=value, label=label)


def _builtin_field(
    key: str,
    label: str,
    field_type: FormFieldInputType,
    section_id: str,
    order: int,
    *,
    is_required: bool = False,
    is_core_locked: bool = False,
    placeholder: str | None = None,
    help_text: str | None = None,
    regex_pattern: str | None = None,
    options: list[FormFieldOption] | None = None,
    default_value: str | bool | float | int | None = None,
) -> FormFieldConfig:
    return FormFieldConfig(
        field_key=key,
        source=FormFieldSource.BUILTIN,
        label=label,
        field_type=field_type,
        section_id=section_id,
        order=order,
        is_required=is_required or is_core_locked,
        is_visible=True,
        is_core_locked=is_core_locked,
        placeholder=placeholder,
        help_text=help_text,
        regex_pattern=regex_pattern,
        options=options or [],
        default_value=default_value,
    )


_RESIDENCY_OPTIONS = [
    _opt(ResidencyType.INSIDE_QUARTER.value, "Inside Station Quarters"),
    _opt(ResidencyType.OUTSIDE_CIVIL.value, "Outside Civil Locality"),
    _opt(ResidencyType.INSTITUTIONAL_ENCLAVE.value, "Institutional Enclave (Sgt & Above)"),
    _opt(ResidencyType.LIVING_IN_CPL_BELOW.value, "Living In (Cpl & Below)"),
]

_GENDER_OPTIONS = [
    _opt("MALE", "Male"),
    _opt("FEMALE", "Female"),
    _opt("OTHER", "Other"),
]

_DEFAULT_STATION_UNITS: tuple[tuple[str, str, str], ...] = (
    ("43 WING OPS", "43 Wing Ops", "Wing"),
    ("STATION HQ", "Station Headquarters", "HQ"),
    ("33 SQN", "33 Squadron", "Flying"),
    ("109 HU", "109 Helicopter Unit", "Flying"),
    ("5 BRD", "5 Base Repair Depot", "BRD"),
    ("MES SULUR", "MES Sulur / AGE B&R", "MES"),
    ("DSC PLATOON", "DSC Security Platoon", "Security"),
    ("SMC", "Station Medicare Centre", "Medical"),
    ("KV SULUR", "Kendriya Vidyalaya Sulur", "School"),
    ("TECH FLIGHT", "Technical Flight", "Technical"),
    ("LOGISTICS WING", "Logistics Wing", "Logistics"),
)

_PV_OPTIONS = [
    _opt(PoliceVerificationStatus.VERIFIED.value, "Verified"),
    _opt(PoliceVerificationStatus.PROVISIONAL_ONLINE.value, "Provisional Online"),
    _opt(PoliceVerificationStatus.NOT_REQUIRED.value, "Not Required"),
    _opt(PoliceVerificationStatus.EXPIRED.value, "Expired"),
]

_DEFAULT_SPONSOR_TYPES: tuple[tuple[str, str, str | None, bool], ...] = (
    (SponsorType.AF_PERSONNEL.value, "AF Personnel", "Serving Indian Air Force personnel", True),
    (SponsorType.ALLIED_DRDO.value, "Allied / DRDO", "Allied forces and DRDO staff", True),
    (SponsorType.DSC_MES.value, "DSC / MES", "DSC Platoon and MES staff", True),
    (SponsorType.SHOPKEEPER.value, "Commercial Shopkeeper", "Station complex vendor", True),
    (SponsorType.DHABA_OWNER.value, "Dhaba / Canteen Owner", "Authorized wet canteen", True),
    (SponsorType.LABOUR_SUPERVISOR.value, "Labour Supervisor", "Civil works supervisor", True),
    (SponsorType.MESS_ADMIN.value, "Mess Admin", "Officers / SNCOs / Airmen mess admin", True),
    (SponsorType.PARTNER_ORG.value, "Partner Agency", "Contracted civil/PSU agency", True),
    (SponsorType.SCHOOL_ADMIN.value, "School Admin", "KV / AF School admin", True),
    ("OTHER", "Other / Custom Classification", "Fallback custom sponsor classification", True),
)

_SPONSOR_TYPE_OPTIONS = [
    _opt(code, label) for code, label, _desc, _is_builtin in _DEFAULT_SPONSOR_TYPES
]

_FAMILY_REL_OPTIONS = [
    _opt("SPOUSE", "Spouse (Husband / Wife)"),
    _opt("SON", "Son"),
    _opt("DAUGHTER", "Daughter"),
    _opt("FATHER", "Father"),
    _opt("MOTHER", "Mother"),
    _opt("OTHER_DEPENDENT", "Other Dependent / Relative"),
]

_DOMESTIC_REL_OPTIONS = [
    _opt("DOMESTIC_HELPER", "Domestic Helper / Maid"),
    _opt("COOK", "Cook / Caretaker"),
    _opt("DRIVER", "Driver / Chauffeur"),
    _opt("GARDENER", "Gardener / Maintenance"),
    _opt("SHOP_STAFF_HELPER", "Shop / Commercial Helper"),
    _opt("QUARTER_GUEST", "Quarter / Family Guest"),
]

_CONTRACTOR_ROLE_OPTIONS = [
    _opt("CONTRACT_WORKER", "Worker / Skilled Labour"),
    _opt("SITE_SUPERVISOR", "Site Supervisor / Foreman"),
    _opt("TECHNICIAN", "Technician / Electrician"),
    _opt("SHOP_HELPER", "Shop Counter / Canteen Helper"),
    _opt("MESS_STAFF", "Mess / Kitchen Staff"),
    _opt("DELIVERY_STAFF", "Supply / Delivery Staff"),
    _opt("OTHER", "Other (Specify Custom Role)"),
]


def _default_pass_master_personnel() -> tuple[
    str, str, str, StationCategory, FormTemplateSchemaPayload
]:
    sections = [
        FormSectionConfig(
            section_id="identity_details",
            title="Identity Details & Validity",
            description="Core service identity, unit, residency, and pass validity window",
            order=0,
        ),
        FormSectionConfig(
            section_id="verification_docs",
            title="Verification & Credential Custody",
            description="Offline document verification and RFID token details",
            order=1,
        ),
    ]
    fields = [
        _builtin_field(
            "category",
            "Station Category",
            FormFieldInputType.DROPDOWN,
            "identity_details",
            0,
            is_core_locked=True,
            options=[
                _opt(StationCategory.IAF_SERVING.value, "IAF Serving Personnel"),
                _opt(StationCategory.DEFENCE_CIVILIAN.value, "Defence Civilian"),
                _opt(StationCategory.ALLIED_FORCE_DRDO.value, "Allied Force / DRDO"),
                _opt(StationCategory.DSC_PERSONNEL.value, "DSC Personnel"),
            ],
            default_value=StationCategory.IAF_SERVING.value,
        ),
        _builtin_field(
            "full_name",
            "Full Legal Name",
            FormFieldInputType.TEXT,
            "identity_details",
            1,
            is_core_locked=True,
            placeholder="As verified on offline ID / service record",
        ),
        _builtin_field(
            "service_or_emp_no",
            "Service / Employee No",
            FormFieldInputType.ALPHANUMERIC,
            "identity_details",
            2,
            is_core_locked=True,
            placeholder="e.g., IAF-31892 or 28491-F",
        ),
        _builtin_field(
            "rank_or_title",
            "Rank or Role Title",
            FormFieldInputType.TEXT,
            "identity_details",
            3,
            placeholder="e.g., Sqn Ldr, PGT, Section Officer",
        ),
        _builtin_field(
            "unit_or_org",
            "Unit / Squadron / Organization",
            FormFieldInputType.TEXT,
            "identity_details",
            4,
            placeholder="e.g., 43 WING OPS, MES SULUR",
        ),
        _builtin_field(
            "trade_or_branch",
            "Trade / Branch",
            FormFieldInputType.TEXT,
            "identity_details",
            5,
            placeholder="e.g., F(P), Electrician, Admin",
        ),
        _builtin_field(
            "residency_type",
            "Residency Classification",
            FormFieldInputType.DROPDOWN,
            "identity_details",
            6,
            options=_RESIDENCY_OPTIONS,
            default_value=ResidencyType.INSIDE_QUARTER.value,
        ),
        _builtin_field(
            "quarter_or_address",
            "Quarter No or Local Locality",
            FormFieldInputType.TEXT,
            "identity_details",
            7,
            placeholder="e.g., Qtr 14-B or Sulur Town",
        ),
        _builtin_field(
            "phone",
            "Contact Phone",
            FormFieldInputType.PHONE,
            "identity_details",
            8,
            placeholder="10-digit station/mobile number",
        ),
        _builtin_field(
            "valid_from",
            "Valid From",
            FormFieldInputType.DATE,
            "identity_details",
            9,
            is_core_locked=True,
        ),
        _builtin_field(
            "valid_until",
            "Valid Until",
            FormFieldInputType.DATE,
            "identity_details",
            10,
            is_core_locked=True,
        ),
        _builtin_field(
            "gov_id_verified_offline",
            "Offline Govt / Service ID Visually Checked",
            FormFieldInputType.BOOLEAN,
            "verification_docs",
            0,
            default_value=False,
        ),
        _builtin_field(
            "gov_id_type",
            "Checked Document Label",
            FormFieldInputType.TEXT,
            "verification_docs",
            1,
            placeholder="Official / Service ID, Aadhaar / Govt ID, Voter / DL / PAN, Other",
        ),
        _builtin_field(
            "id_card_number_masked",
            "ID Card Reference (Last 4 Digits for Aadhaar)",
            FormFieldInputType.TEXT,
            "verification_docs",
            2,
            placeholder="Last 4 digits for Aadhaar or full non-Aadhaar ID ref",
        ),
        _builtin_field(
            "rfid_card_no",
            "Assigned RFID Token",
            FormFieldInputType.ALPHANUMERIC,
            "verification_docs",
            3,
            placeholder="Tap or scan RFID token at Step 3",
        ),
        _builtin_field(
            "father_name",
            "Father's / Guardian Name",
            FormFieldInputType.TEXT,
            "identity_details",
            11,
        ),
        _builtin_field(
            "gender",
            "Gender",
            FormFieldInputType.DROPDOWN,
            "identity_details",
            12,
            options=_GENDER_OPTIONS,
        ),
        _builtin_field(
            "date_of_birth",
            "Date of Birth",
            FormFieldInputType.DATE,
            "identity_details",
            13,
        ),
        _builtin_field(
            "valid_from_time",
            "Valid From Time (24H)",
            FormFieldInputType.TIME,
            "identity_details",
            14,
            default_value="00:00",
        ),
        _builtin_field(
            "valid_until_time",
            "Valid Until Time (24H)",
            FormFieldInputType.TIME,
            "identity_details",
            15,
            default_value="23:59",
        ),
    ]
    return (
        "Station Personnel Pass",
        "Pass Enrollment — Master Personnel",
        "IAF Serving, Defence Civilian, Allied/DRDO, and DSC personnel passes",
        StationCategory.IAF_SERVING,
        FormTemplateSchemaPayload(sections=sections, fields=fields),
    )


def _default_pass_dependent_family() -> tuple[
    str, str, str, StationCategory, FormTemplateSchemaPayload
]:
    sections = [
        FormSectionConfig(
            section_id="sponsor_link",
            title="Sponsor Employee Link & Relationship",
            description="Link dependent to station employee and quarter allotment",
            order=0,
        ),
        FormSectionConfig(
            section_id="identity_details",
            title="Dependent Details & Validity",
            description="Dependent name, address, phone, and pass validity bounds",
            order=1,
        ),
        FormSectionConfig(
            section_id="verification_docs",
            title="Verification & Credential Custody",
            description="Offline ID confirmation and RFID card details",
            order=2,
        ),
    ]
    fields = [
        _builtin_field(
            "sponsor_identity_id",
            "Linked Employee Sponsor",
            FormFieldInputType.TEXT,
            "sponsor_link",
            0,
            is_core_locked=True,
        ),
        _builtin_field(
            "relationship_label",
            "Relationship with Selected Employee",
            FormFieldInputType.DROPDOWN,
            "sponsor_link",
            1,
            is_core_locked=True,
            options=_FAMILY_REL_OPTIONS,
            default_value="SPOUSE",
        ),
        _builtin_field(
            "quarter_no",
            "Station Quarter Number",
            FormFieldInputType.ALPHANUMERIC,
            "sponsor_link",
            2,
            placeholder="e.g., 14-B",
        ),
        _builtin_field(
            "is_govt_employee",
            "Government-Employed Spouse",
            FormFieldInputType.BOOLEAN,
            "sponsor_link",
            3,
            default_value=False,
        ),
        _builtin_field(
            "full_name",
            "Full Legal Name",
            FormFieldInputType.TEXT,
            "identity_details",
            0,
            is_core_locked=True,
            placeholder="As printed on Card / Offline QR",
        ),
        _builtin_field(
            "quarter_or_address",
            "Permanent Address / Station Quarter",
            FormFieldInputType.TEXT,
            "identity_details",
            1,
            placeholder="Permanent home address",
        ),
        _builtin_field(
            "phone",
            "Contact Phone",
            FormFieldInputType.PHONE,
            "identity_details",
            2,
            placeholder="10-digit station/mobile number",
        ),
        _builtin_field(
            "service_or_emp_no",
            "Govt / Service Employee No (if Govt Spouse)",
            FormFieldInputType.ALPHANUMERIC,
            "identity_details",
            3,
        ),
        _builtin_field(
            "rank_or_title",
            "Rank or Role Title",
            FormFieldInputType.TEXT,
            "identity_details",
            4,
        ),
        _builtin_field(
            "unit_or_org",
            "Unit / Organization",
            FormFieldInputType.TEXT,
            "identity_details",
            5,
        ),
        _builtin_field(
            "trade_or_branch",
            "Trade / Branch",
            FormFieldInputType.TEXT,
            "identity_details",
            6,
        ),
        _builtin_field(
            "residency_type",
            "Residency Classification",
            FormFieldInputType.DROPDOWN,
            "identity_details",
            7,
            options=_RESIDENCY_OPTIONS,
            default_value=ResidencyType.INSIDE_QUARTER.value,
        ),
        _builtin_field(
            "valid_from",
            "Valid From",
            FormFieldInputType.DATE,
            "identity_details",
            8,
            is_core_locked=True,
        ),
        _builtin_field(
            "valid_until",
            "Valid Until",
            FormFieldInputType.DATE,
            "identity_details",
            9,
            is_core_locked=True,
        ),
        _builtin_field(
            "gov_id_verified_offline",
            "Offline Govt / Service ID Visually Checked",
            FormFieldInputType.BOOLEAN,
            "verification_docs",
            0,
            default_value=False,
        ),
        _builtin_field(
            "gov_id_type",
            "Checked Document Label",
            FormFieldInputType.TEXT,
            "verification_docs",
            1,
        ),
        _builtin_field(
            "id_card_number_masked",
            "ID Card Reference (Last 4 Digits for Aadhaar)",
            FormFieldInputType.TEXT,
            "verification_docs",
            2,
        ),
        _builtin_field(
            "rfid_card_no",
            "Assigned RFID Token",
            FormFieldInputType.ALPHANUMERIC,
            "verification_docs",
            3,
        ),
        _builtin_field(
            "father_name",
            "Father's / Guardian Name",
            FormFieldInputType.TEXT,
            "identity_details",
            10,
        ),
        _builtin_field(
            "gender",
            "Gender",
            FormFieldInputType.DROPDOWN,
            "identity_details",
            11,
            options=_GENDER_OPTIONS,
        ),
        _builtin_field(
            "date_of_birth",
            "Date of Birth",
            FormFieldInputType.DATE,
            "identity_details",
            12,
        ),
        _builtin_field(
            "valid_from_time",
            "Valid From Time (24H)",
            FormFieldInputType.TIME,
            "identity_details",
            13,
            default_value="00:00",
        ),
        _builtin_field(
            "valid_until_time",
            "Valid Until Time (24H)",
            FormFieldInputType.TIME,
            "identity_details",
            14,
            default_value="23:59",
        ),
    ]
    return (
        "Family Dependent Pass",
        "Pass Enrollment — Family Dependent (.F)",
        "Spouses, children, and parents linked to active station personnel",
        StationCategory.FAMILY_DEPENDENT,
        FormTemplateSchemaPayload(sections=sections, fields=fields),
    )


def _default_pass_domestic_and_guest() -> tuple[
    str, str, str, StationCategory, FormTemplateSchemaPayload
]:
    sections = [
        FormSectionConfig(
            section_id="sponsor_link",
            title="Sponsor & Engagement Role",
            description="Link domestic staff or quarter guest to active sponsor",
            order=0,
        ),
        FormSectionConfig(
            section_id="identity_details",
            title="Pass Holder Details & Validity",
            description="Personal information, locality, and validity dates",
            order=1,
        ),
        FormSectionConfig(
            section_id="police_verification",
            title="Police Verification & Document Check",
            description="PV status, reference number, and offline ID audit",
            order=2,
        ),
    ]
    fields = [
        _builtin_field(
            "sponsor_identity_id",
            "Primary Sponsor",
            FormFieldInputType.TEXT,
            "sponsor_link",
            0,
            is_core_locked=True,
        ),
        _builtin_field(
            "sponsor_type",
            "Sponsor Classification",
            FormFieldInputType.DROPDOWN,
            "sponsor_link",
            1,
            options=_SPONSOR_TYPE_OPTIONS,
            default_value=SponsorType.AF_PERSONNEL.value,
        ),
        _builtin_field(
            "relationship_label",
            "Engagement / Role Label",
            FormFieldInputType.DROPDOWN,
            "sponsor_link",
            2,
            options=_DOMESTIC_REL_OPTIONS,
            default_value="DOMESTIC_HELPER",
        ),
        _builtin_field(
            "quarter_no",
            "Quarter / Shop Location",
            FormFieldInputType.ALPHANUMERIC,
            "sponsor_link",
            3,
        ),
        _builtin_field(
            "category",
            "Station Category",
            FormFieldInputType.DROPDOWN,
            "identity_details",
            0,
            is_core_locked=True,
            options=[
                _opt(StationCategory.DOMESTIC_SERVANT.value, "Domestic Servant / Staff"),
                _opt(
                    StationCategory.DOMESTIC_SERVANT_FAMILY_GUEST.value,
                    "Domestic Staff's Family / Guest",
                ),
                _opt(StationCategory.QUARTER_GUEST.value, "Quarter Guest"),
            ],
            default_value=StationCategory.DOMESTIC_SERVANT.value,
        ),
        _builtin_field(
            "full_name",
            "Full Legal Name",
            FormFieldInputType.TEXT,
            "identity_details",
            1,
            is_core_locked=True,
        ),
        _builtin_field(
            "service_or_emp_no",
            "Employee / Reference No",
            FormFieldInputType.ALPHANUMERIC,
            "identity_details",
            2,
        ),
        _builtin_field(
            "rank_or_title",
            "Role / Designation",
            FormFieldInputType.TEXT,
            "identity_details",
            3,
        ),
        _builtin_field(
            "unit_or_org",
            "Unit / Quarter Block",
            FormFieldInputType.TEXT,
            "identity_details",
            4,
        ),
        _builtin_field(
            "trade_or_branch",
            "Trade / Branch",
            FormFieldInputType.TEXT,
            "identity_details",
            5,
        ),
        _builtin_field(
            "residency_type",
            "Residency Classification",
            FormFieldInputType.DROPDOWN,
            "identity_details",
            6,
            options=_RESIDENCY_OPTIONS,
            default_value=ResidencyType.OUTSIDE_CIVIL.value,
        ),
        _builtin_field(
            "quarter_or_address",
            "Quarter No or Local Locality",
            FormFieldInputType.TEXT,
            "identity_details",
            7,
        ),
        _builtin_field(
            "phone",
            "Contact Phone",
            FormFieldInputType.PHONE,
            "identity_details",
            8,
        ),
        _builtin_field(
            "valid_from",
            "Valid From",
            FormFieldInputType.DATE,
            "identity_details",
            9,
            is_core_locked=True,
        ),
        _builtin_field(
            "valid_until",
            "Valid Until",
            FormFieldInputType.DATE,
            "identity_details",
            10,
            is_core_locked=True,
        ),
        _builtin_field(
            "gov_id_verified_offline",
            "Offline Govt / Service ID Visually Checked",
            FormFieldInputType.BOOLEAN,
            "police_verification",
            0,
            default_value=False,
        ),
        _builtin_field(
            "gov_id_type",
            "Checked Document Label",
            FormFieldInputType.TEXT,
            "police_verification",
            1,
        ),
        _builtin_field(
            "id_card_number_masked",
            "ID Card Reference (Last 4 Digits for Aadhaar)",
            FormFieldInputType.TEXT,
            "police_verification",
            2,
        ),
        _builtin_field(
            "rfid_card_no",
            "Assigned RFID Token",
            FormFieldInputType.ALPHANUMERIC,
            "police_verification",
            3,
        ),
        _builtin_field(
            "pv_status",
            "Police Verification (PV) Status",
            FormFieldInputType.DROPDOWN,
            "police_verification",
            4,
            options=_PV_OPTIONS,
            default_value=PoliceVerificationStatus.VERIFIED.value,
        ),
        _builtin_field(
            "pv_reference_no",
            "PV File Reference",
            FormFieldInputType.ALPHANUMERIC,
            "police_verification",
            5,
        ),
        _builtin_field(
            "pv_reference_date",
            "PV Reference Date",
            FormFieldInputType.DATE,
            "police_verification",
            6,
        ),
        _builtin_field(
            "pv_valid_until",
            "PV Valid Until",
            FormFieldInputType.DATE,
            "police_verification",
            7,
        ),
        _builtin_field(
            "father_name",
            "Father's / Husband Name",
            FormFieldInputType.TEXT,
            "identity_details",
            11,
        ),
        _builtin_field(
            "gender",
            "Gender",
            FormFieldInputType.DROPDOWN,
            "identity_details",
            12,
            options=_GENDER_OPTIONS,
        ),
        _builtin_field(
            "date_of_birth", "Date of Birth", FormFieldInputType.DATE, "identity_details", 13
        ),
        _builtin_field(
            "height_cm", "Height (cm)", FormFieldInputType.NUMBER_INT, "identity_details", 14
        ),
        _builtin_field(
            "eye_color", "Color of Eye", FormFieldInputType.TEXT, "identity_details", 15
        ),
        _builtin_field(
            "hair_color", "Color of Hair", FormFieldInputType.TEXT, "identity_details", 16
        ),
        _builtin_field(
            "visible_identification_mark",
            "Visible Identification Mark",
            FormFieldInputType.TEXT,
            "identity_details",
            17,
        ),
        _builtin_field(
            "valid_from_time",
            "Valid From Time (24H)",
            FormFieldInputType.TIME,
            "identity_details",
            18,
            default_value="00:00",
        ),
        _builtin_field(
            "valid_until_time",
            "Valid Until Time (24H)",
            FormFieldInputType.TIME,
            "identity_details",
            19,
            default_value="23:59",
        ),
    ]
    return (
        "Domestic Helper & Quarter Guest Pass",
        "Pass Enrollment — Domestic & Guest (.S / .G)",
        "Quarter maids, drivers, cooks, and resident guests",
        StationCategory.DOMESTIC_SERVANT,
        FormTemplateSchemaPayload(sections=sections, fields=fields),
    )


def _default_pass_contractor() -> tuple[str, str, str, StationCategory, FormTemplateSchemaPayload]:
    sections = [
        FormSectionConfig(
            section_id="contractor_link",
            title="Firm Master or Branch Worker Link",
            description="Create a firm/shop master or attach branch workers",
            order=0,
        ),
        FormSectionConfig(
            section_id="identity_details",
            title="Contractor / Worker Details & Validity",
            description="Category, legal name, organization, and pass dates",
            order=1,
        ),
        FormSectionConfig(
            section_id="police_verification",
            title="Police Verification & Compliance",
            description="PV certificate tracking and offline ID verification",
            order=2,
        ),
    ]
    fields = [
        _builtin_field(
            "parent_contractor_id",
            "Linked Contractor / Shop Master",
            FormFieldInputType.TEXT,
            "contractor_link",
            0,
        ),
        _builtin_field(
            "org_prefix",
            "Firm / Shop Short Prefix",
            FormFieldInputType.ALPHANUMERIC,
            "contractor_link",
            1,
        ),
        _builtin_field(
            "is_org_anchor_only",
            "Org Anchor Only (No FRT Gate Access)",
            FormFieldInputType.BOOLEAN,
            "contractor_link",
            2,
            default_value=False,
        ),
        _builtin_field(
            "relationship_label",
            "Branch / Worker Role",
            FormFieldInputType.DROPDOWN,
            "contractor_link",
            3,
            options=_CONTRACTOR_ROLE_OPTIONS,
            default_value="CONTRACT_WORKER",
        ),
        _builtin_field(
            "category",
            "Station Category",
            FormFieldInputType.DROPDOWN,
            "identity_details",
            0,
            is_core_locked=True,
            options=[
                _opt(StationCategory.MES_WORKER.value, "MES Contract Worker"),
                _opt(StationCategory.PARTNER_AGENCY.value, "Partner Agency"),
                _opt(StationCategory.COMMERCIAL_SHOP_MESS.value, "Commercial Shop / Mess"),
                _opt(StationCategory.SERVICE_VISITOR.value, "Official Service Visitor"),
            ],
            default_value=StationCategory.MES_WORKER.value,
        ),
        _builtin_field(
            "full_name",
            "Full Legal Name",
            FormFieldInputType.TEXT,
            "identity_details",
            1,
            is_core_locked=True,
        ),
        _builtin_field(
            "rank_or_title",
            "Custom Role Note",
            FormFieldInputType.TEXT,
            "identity_details",
            2,
        ),
        _builtin_field(
            "unit_or_org",
            "Firm / Organization Name",
            FormFieldInputType.TEXT,
            "identity_details",
            3,
        ),
        _builtin_field(
            "trade_or_branch",
            "Trade / Branch",
            FormFieldInputType.TEXT,
            "identity_details",
            4,
        ),
        _builtin_field(
            "residency_type",
            "Residency Classification",
            FormFieldInputType.DROPDOWN,
            "identity_details",
            5,
            options=_RESIDENCY_OPTIONS,
            default_value=ResidencyType.OUTSIDE_CIVIL.value,
        ),
        _builtin_field(
            "quarter_or_address",
            "Site Location or Local Address",
            FormFieldInputType.TEXT,
            "identity_details",
            6,
        ),
        _builtin_field(
            "phone",
            "Contact Phone",
            FormFieldInputType.PHONE,
            "identity_details",
            7,
        ),
        _builtin_field(
            "valid_from",
            "Valid From",
            FormFieldInputType.DATE,
            "identity_details",
            8,
            is_core_locked=True,
        ),
        _builtin_field(
            "valid_until",
            "Valid Until",
            FormFieldInputType.DATE,
            "identity_details",
            9,
            is_core_locked=True,
        ),
        _builtin_field(
            "gov_id_verified_offline",
            "Offline Govt / Service ID Visually Checked",
            FormFieldInputType.BOOLEAN,
            "police_verification",
            0,
            default_value=False,
        ),
        _builtin_field(
            "gov_id_type",
            "Checked Document Label",
            FormFieldInputType.TEXT,
            "police_verification",
            1,
        ),
        _builtin_field(
            "id_card_number_masked",
            "ID Card Reference (Last 4 Digits for Aadhaar)",
            FormFieldInputType.TEXT,
            "police_verification",
            2,
        ),
        _builtin_field(
            "rfid_card_no",
            "Assigned RFID Token",
            FormFieldInputType.ALPHANUMERIC,
            "police_verification",
            3,
        ),
        _builtin_field(
            "pv_status",
            "Police Verification (PV) Status",
            FormFieldInputType.DROPDOWN,
            "police_verification",
            4,
            options=_PV_OPTIONS,
            default_value=PoliceVerificationStatus.PROVISIONAL_ONLINE.value,
        ),
        _builtin_field(
            "pv_reference_no",
            "PV File Reference",
            FormFieldInputType.ALPHANUMERIC,
            "police_verification",
            5,
        ),
        _builtin_field(
            "pv_reference_date",
            "PV Reference Date",
            FormFieldInputType.DATE,
            "police_verification",
            6,
        ),
        _builtin_field(
            "pv_valid_until",
            "PV Valid Until",
            FormFieldInputType.DATE,
            "police_verification",
            7,
        ),
        _builtin_field(
            "work_type", "Nature / Type of Work", FormFieldInputType.TEXT, "identity_details", 10
        ),
        _builtin_field(
            "work_place",
            "Work Place / Site Location",
            FormFieldInputType.TEXT,
            "identity_details",
            11,
        ),
        _builtin_field(
            "father_name",
            "Father's / Husband Name",
            FormFieldInputType.TEXT,
            "identity_details",
            12,
        ),
        _builtin_field(
            "gender",
            "Gender",
            FormFieldInputType.DROPDOWN,
            "identity_details",
            13,
            options=_GENDER_OPTIONS,
        ),
        _builtin_field(
            "date_of_birth", "Date of Birth", FormFieldInputType.DATE, "identity_details", 14
        ),
        _builtin_field(
            "height_cm", "Height (cm)", FormFieldInputType.NUMBER_INT, "identity_details", 15
        ),
        _builtin_field(
            "eye_color", "Color of Eye", FormFieldInputType.TEXT, "identity_details", 16
        ),
        _builtin_field(
            "hair_color", "Color of Hair", FormFieldInputType.TEXT, "identity_details", 17
        ),
        _builtin_field(
            "visible_identification_mark",
            "Visible Identification Mark",
            FormFieldInputType.TEXT,
            "identity_details",
            18,
        ),
        _builtin_field(
            "valid_from_time",
            "Valid From Time (24H)",
            FormFieldInputType.TIME,
            "identity_details",
            19,
            default_value="00:00",
        ),
        _builtin_field(
            "valid_until_time",
            "Valid Until Time (24H)",
            FormFieldInputType.TIME,
            "identity_details",
            20,
            default_value="23:59",
        ),
    ]
    return (
        "Contractor, Agency & Shop Pass",
        "Pass Enrollment — Contractor & Institutional",
        "MES workers, partner agencies, canteens, and commercial shops",
        StationCategory.MES_WORKER,
        FormTemplateSchemaPayload(sections=sections, fields=fields),
    )


def _default_pass_school_veteran() -> tuple[
    str, str, str, StationCategory, FormTemplateSchemaPayload
]:
    sections = [
        FormSectionConfig(
            section_id="identity_details",
            title="Identity Details & Validity",
            description="KV School student/guardian or Ex-Serviceman pass holder",
            order=0,
        ),
        FormSectionConfig(
            section_id="school_veteran_meta",
            title="School & Veteran Specifics",
            description="School roll / class details or ECHS / PPO identification",
            order=1,
        ),
    ]
    fields = [
        _builtin_field(
            "category",
            "Station Category",
            FormFieldInputType.DROPDOWN,
            "identity_details",
            0,
            is_core_locked=True,
            options=[
                _opt(StationCategory.SCHOOL_GUARDIAN_STUDENT.value, "KV School Guardian / Student"),
                _opt(StationCategory.EX_SERVICEMAN.value, "Ex-Serviceman / Veteran"),
            ],
            default_value=StationCategory.SCHOOL_GUARDIAN_STUDENT.value,
        ),
        _builtin_field(
            "full_name",
            "Full Legal Name",
            FormFieldInputType.TEXT,
            "identity_details",
            1,
            is_core_locked=True,
        ),
        _builtin_field(
            "service_or_emp_no",
            "Service / Reference No",
            FormFieldInputType.ALPHANUMERIC,
            "identity_details",
            2,
        ),
        _builtin_field(
            "rank_or_title",
            "Rank or Guardian Title",
            FormFieldInputType.TEXT,
            "identity_details",
            3,
        ),
        _builtin_field(
            "unit_or_org",
            "Unit / School Wing",
            FormFieldInputType.TEXT,
            "identity_details",
            4,
        ),
        _builtin_field(
            "trade_or_branch",
            "Branch / Stream",
            FormFieldInputType.TEXT,
            "identity_details",
            5,
        ),
        _builtin_field(
            "residency_type",
            "Residency Classification",
            FormFieldInputType.DROPDOWN,
            "identity_details",
            6,
            options=_RESIDENCY_OPTIONS,
            default_value=ResidencyType.OUTSIDE_CIVIL.value,
        ),
        _builtin_field(
            "quarter_or_address",
            "Address / Station Quarter",
            FormFieldInputType.TEXT,
            "identity_details",
            7,
        ),
        _builtin_field(
            "phone",
            "Contact Phone",
            FormFieldInputType.PHONE,
            "identity_details",
            8,
        ),
        _builtin_field(
            "valid_from",
            "Valid From",
            FormFieldInputType.DATE,
            "identity_details",
            9,
            is_core_locked=True,
        ),
        _builtin_field(
            "valid_until",
            "Valid Until",
            FormFieldInputType.DATE,
            "identity_details",
            10,
            is_core_locked=True,
        ),
        _builtin_field(
            "gov_id_verified_offline",
            "Offline Govt / Service ID Visually Checked",
            FormFieldInputType.BOOLEAN,
            "school_veteran_meta",
            0,
            default_value=False,
        ),
        _builtin_field(
            "gov_id_type",
            "Checked Document Label",
            FormFieldInputType.TEXT,
            "school_veteran_meta",
            1,
        ),
        _builtin_field(
            "id_card_number_masked",
            "ID Card Reference (Last 4 Digits for Aadhaar)",
            FormFieldInputType.TEXT,
            "school_veteran_meta",
            2,
        ),
        _builtin_field(
            "rfid_card_no",
            "Assigned RFID Token",
            FormFieldInputType.ALPHANUMERIC,
            "school_veteran_meta",
            3,
        ),
        _builtin_field(
            "school_code",
            "School Code",
            FormFieldInputType.ALPHANUMERIC,
            "school_veteran_meta",
            4,
            default_value="KVS-SULUR",
        ),
        _builtin_field(
            "student_roll",
            "Student Roll Number",
            FormFieldInputType.ALPHANUMERIC,
            "school_veteran_meta",
            5,
        ),
        _builtin_field(
            "student_class_section",
            "Relation & Class Section",
            FormFieldInputType.TEXT,
            "school_veteran_meta",
            6,
        ),
        _builtin_field(
            "dormant_student",
            "Dormant Student Profile (Guardian Pass Only)",
            FormFieldInputType.BOOLEAN,
            "school_veteran_meta",
            7,
            default_value=False,
        ),
        _builtin_field(
            "echs_or_ppo_no",
            "ECHS / PPO Card Number",
            FormFieldInputType.ALPHANUMERIC,
            "school_veteran_meta",
            8,
        ),
        _builtin_field(
            "purpose_or_place",
            "ESM Purpose / Place (Canteen, ECHS, Custom)",
            FormFieldInputType.TEXT,
            "school_veteran_meta",
            9,
        ),
        _builtin_field(
            "father_name",
            "Father's / Guardian Name",
            FormFieldInputType.TEXT,
            "identity_details",
            11,
        ),
        _builtin_field(
            "gender",
            "Gender",
            FormFieldInputType.DROPDOWN,
            "identity_details",
            12,
            options=_GENDER_OPTIONS,
        ),
        _builtin_field(
            "date_of_birth", "Date of Birth", FormFieldInputType.DATE, "identity_details", 13
        ),
        _builtin_field(
            "valid_from_time",
            "Valid From Time (24H)",
            FormFieldInputType.TIME,
            "identity_details",
            14,
            default_value="00:00",
        ),
        _builtin_field(
            "valid_until_time",
            "Valid Until Time (24H)",
            FormFieldInputType.TIME,
            "identity_details",
            15,
            default_value="23:59",
        ),
    ]
    return (
        "KV School & Ex-Serviceman Pass",
        "Pass Enrollment — School & Veteran",
        "KV School students/guardians and ECHS veteran fast-track passes",
        StationCategory.SCHOOL_GUARDIAN_STUDENT,
        FormTemplateSchemaPayload(sections=sections, fields=fields),
    )


def _default_vehicle_enrollment() -> tuple[
    str, str, str, StationCategory | None, FormTemplateSchemaPayload
]:
    sections = [
        FormSectionConfig(
            section_id="vehicle_identity",
            title="Owner, Plate & Vehicle Profile",
            description="Vehicle registration plate, owner pass link, and classification",
            order=0,
        ),
        FormSectionConfig(
            section_id="certificates",
            title="Vehicle Compliance Certificates",
            description="RC, Driving Licence, Insurance, and PUC certificates",
            order=1,
        ),
        FormSectionConfig(
            section_id="permit_validity",
            title="Station Permit Validity",
            description="Station vehicle pass validity window",
            order=2,
        ),
    ]
    fields = [
        _builtin_field(
            "owner_identity_id",
            "Owner / Sponsor Identity",
            FormFieldInputType.TEXT,
            "vehicle_identity",
            0,
            is_core_locked=True,
        ),
        _builtin_field(
            "plate_number",
            "Registration Plate Number",
            FormFieldInputType.ALPHANUMERIC,
            "vehicle_identity",
            1,
            is_core_locked=True,
            placeholder="e.g., TN37AF1234 or ↑22D123456A",
            regex_pattern=DEFAULT_INDIAN_MILITARY_PLATE_REGEX,
        ),
        _builtin_field(
            "plate_format",
            "Plate Format",
            FormFieldInputType.DROPDOWN,
            "vehicle_identity",
            2,
            options=[
                _opt("CIVILIAN_HSRP", "Civilian HSRP"),
                _opt("BHARAT_SERIES", "Bharat Series (BH)"),
                _opt("MILITARY_BROAD_ARROW", "Military Broad Arrow (↑)"),
                _opt("SPECIAL_INSTITUTIONAL", "Special Institutional"),
            ],
            default_value="CIVILIAN_HSRP",
        ),
        _builtin_field(
            "vehicle_category",
            "Vehicle Category",
            FormFieldInputType.DROPDOWN,
            "vehicle_identity",
            3,
            is_core_locked=True,
            options=[
                _opt(VehicleCategory.FOUR_WHEELER.value, "Four Wheeler"),
                _opt(VehicleCategory.TWO_WHEELER.value, "Two Wheeler"),
                _opt(VehicleCategory.HEAVY_COMMERCIAL.value, "Heavy Commercial"),
                _opt(VehicleCategory.SCHOOL_BUS.value, "School Bus"),
                _opt(VehicleCategory.MILITARY_SERVICE_VEHICLE.value, "Military Service Vehicle"),
                _opt(VehicleCategory.EMERGENCY_CONVOY.value, "Emergency / Convoy"),
            ],
            default_value=VehicleCategory.FOUR_WHEELER.value,
        ),
        _builtin_field(
            "make_model",
            "Make & Model",
            FormFieldInputType.TEXT,
            "vehicle_identity",
            4,
            is_required=True,
            placeholder="e.g., Maruti Brezza / Ashok Leyland Stallion",
        ),
        _builtin_field(
            "color",
            "Vehicle Color",
            FormFieldInputType.ALPHABETIC,
            "vehicle_identity",
            5,
            is_required=True,
            placeholder="e.g., Olive Green / Silver",
        ),
        _builtin_field(
            "rfid_tag_uid",
            "Windshield / Underbody RFID UID",
            FormFieldInputType.ALPHANUMERIC,
            "vehicle_identity",
            6,
        ),
        _builtin_field(
            "rc_number", "RC Number", FormFieldInputType.ALPHANUMERIC, "certificates", 0
        ),
        _builtin_field("rc_expiry", "RC Valid Until", FormFieldInputType.DATE, "certificates", 1),
        _builtin_field(
            "dl_number", "Driving Licence No", FormFieldInputType.ALPHANUMERIC, "certificates", 2
        ),
        _builtin_field(
            "dl_holder_name", "DL Holder Name", FormFieldInputType.ALPHABETIC, "certificates", 3
        ),
        _builtin_field("dl_expiry", "DL Valid Until", FormFieldInputType.DATE, "certificates", 4),
        _builtin_field(
            "insurance_policy_no",
            "Insurance Policy No",
            FormFieldInputType.ALPHANUMERIC,
            "certificates",
            5,
        ),
        _builtin_field(
            "insurance_provider", "Insurance Provider", FormFieldInputType.TEXT, "certificates", 6
        ),
        _builtin_field(
            "insurance_expiry", "Insurance Valid Until", FormFieldInputType.DATE, "certificates", 7
        ),
        _builtin_field(
            "puc_number", "PUC Certificate No", FormFieldInputType.ALPHANUMERIC, "certificates", 8
        ),
        _builtin_field("puc_expiry", "PUC Valid Until", FormFieldInputType.DATE, "certificates", 9),
        _builtin_field(
            "exempt_puc",
            "Exempt PUC (Military Vehicle)",
            FormFieldInputType.BOOLEAN,
            "certificates",
            10,
            default_value=False,
        ),
        _builtin_field(
            "exempt_insurance",
            "Exempt Insurance (Military Vehicle)",
            FormFieldInputType.BOOLEAN,
            "certificates",
            11,
            default_value=False,
        ),
        _builtin_field(
            "permit_valid_from",
            "Permit Valid From",
            FormFieldInputType.DATE,
            "permit_validity",
            0,
            is_core_locked=True,
        ),
        _builtin_field(
            "permit_valid_until",
            "Permit Valid Until",
            FormFieldInputType.DATE,
            "permit_validity",
            1,
            is_core_locked=True,
        ),
    ]
    return (
        "Vehicle Registration & Compliance (.C1/.C2)",
        "Vehicle Enrollment Form",
        "Sponsor-linked vehicles with 5-certificate compliance and ANPR monitoring",
        None,
        FormTemplateSchemaPayload(sections=sections, fields=fields),
    )


def _default_visitor_pass() -> tuple[
    str, str, str, StationCategory | None, FormTemplateSchemaPayload
]:
    sections = [
        FormSectionConfig(
            section_id="visitor_details",
            title="Visitor Identification",
            description="Visitor name, contact number, and locality",
            order=0,
        ),
        FormSectionConfig(
            section_id="host_escort",
            title="Host, Escort & Security Zone",
            description="Station host, escort officer, visit purpose, and security zone",
            order=1,
        ),
        FormSectionConfig(
            section_id="rfid_gate",
            title="Gate & RFID Token Assignment",
            description="Check-in gate, subzones, and 001-200 physical RFID card",
            order=2,
        ),
    ]
    fields = [
        _builtin_field(
            "visitor_full_name",
            "Visitor Full Name",
            FormFieldInputType.TEXT,
            "visitor_details",
            0,
            is_core_locked=True,
        ),
        _builtin_field(
            "visitor_phone",
            "Visitor Phone",
            FormFieldInputType.PHONE,
            "visitor_details",
            1,
        ),
        _builtin_field(
            "locality_summary",
            "Locality / City",
            FormFieldInputType.TEXT,
            "visitor_details",
            2,
        ),
        _builtin_field(
            "assigned_zone",
            "Security Zone",
            FormFieldInputType.DROPDOWN,
            "host_escort",
            0,
            is_core_locked=True,
            options=[
                _opt(SecurityZone.DOMESTIC_GREEN.value, "Domestic Green Zone"),
                _opt(SecurityZone.SCHOOL_AMBER.value, "School Amber Zone"),
                _opt(SecurityZone.TECHNICAL_RED.value, "Technical Red Zone (Escort)"),
            ],
            default_value=SecurityZone.DOMESTIC_GREEN.value,
        ),
        _builtin_field(
            "host_identity_id",
            "Station Host Identity",
            FormFieldInputType.TEXT,
            "host_escort",
            1,
            is_core_locked=True,
        ),
        _builtin_field(
            "host_quarter_or_unit",
            "Host Quarter / Unit",
            FormFieldInputType.TEXT,
            "host_escort",
            2,
            is_required=True,
        ),
        _builtin_field(
            "escort_identity_id",
            "Authorized Escort Identity",
            FormFieldInputType.TEXT,
            "host_escort",
            3,
        ),
        _builtin_field(
            "purpose_of_visit",
            "Purpose of Visit",
            FormFieldInputType.TEXT,
            "host_escort",
            4,
            is_required=True,
            default_value="Official / Domestic Visit",
        ),
        _builtin_field(
            "checked_in_gate_id",
            "Check-In Gate",
            FormFieldInputType.DROPDOWN,
            "rfid_gate",
            0,
            is_core_locked=True,
            options=[_opt(g, g) for g in STATION_GATES],
            default_value="G2_MAIN",
        ),
        _builtin_field(
            "granular_subzones",
            "Subzones (COE, COM, V2M, HT)",
            FormFieldInputType.TEXT,
            "rfid_gate",
            1,
        ),
        _builtin_field(
            "rfid_card_number",
            "Physical RFID Card # (1-200)",
            FormFieldInputType.NUMBER_INT,
            "rfid_gate",
            2,
        ),
        _builtin_field(
            "visitor_gender",
            "Visitor Gender",
            FormFieldInputType.DROPDOWN,
            "visitor_details",
            3,
            options=_GENDER_OPTIONS,
        ),
        _builtin_field(
            "permanent_address", "Permanent Address", FormFieldInputType.TEXT, "visitor_details", 4
        ),
        _builtin_field(
            "id_card_number_masked",
            "Visitor ID Reference",
            FormFieldInputType.TEXT,
            "visitor_details",
            5,
        ),
        _builtin_field(
            "nationality",
            "Nationality",
            FormFieldInputType.TEXT,
            "visitor_details",
            6,
            default_value="INDIAN",
        ),
        _builtin_field(
            "visit_kind",
            "Visit Type",
            FormFieldInputType.DROPDOWN,
            "host_escort",
            5,
            options=[_opt("OFFICIAL", "Official"), _opt("PERSONAL", "Personal")],
            default_value="PERSONAL",
        ),
        _builtin_field(
            "place_of_visit", "Place / Building of Visit", FormFieldInputType.TEXT, "host_escort", 6
        ),
        _builtin_field(
            "rc_dl_verified", "Vehicle RC / DL Check", FormFieldInputType.TEXT, "host_escort", 7
        ),
        _builtin_field("remarks", "Sentry Remarks", FormFieldInputType.TEXT, "rfid_gate", 3),
        _builtin_field(
            "valid_from_time",
            "Entry Time (24H)",
            FormFieldInputType.TIME,
            "rfid_gate",
            4,
            default_value="00:00",
        ),
        _builtin_field(
            "valid_until_time",
            "Exit Cutoff Time (24H)",
            FormFieldInputType.TIME,
            "rfid_gate",
            5,
            default_value="23:59",
        ),
    ]
    return (
        "Daily Visitor Pass Check-In",
        "Visitor Pass Desk Form",
        "Short-term visitor registration with host, escort, and 200-RFID pool",
        None,
        FormTemplateSchemaPayload(sections=sections, fields=fields),
    )


def _default_operator_registration() -> tuple[
    str, str, str, StationCategory | None, FormTemplateSchemaPayload
]:
    sections = [
        FormSectionConfig(
            section_id="operator_account",
            title="Operator Credentials & Station Role",
            description="Service number, rank, full name, RBAC role, and login password",
            order=0,
        ),
        FormSectionConfig(
            section_id="frt_biometrics",
            title="Pass Desk FRT & Approval Custody",
            description="Biometric approval authorization and desk FRT PIN provisioning",
            order=1,
        ),
    ]
    fields = [
        _builtin_field(
            "service_no",
            "Service / User ID",
            FormFieldInputType.ALPHANUMERIC,
            "operator_account",
            0,
            is_core_locked=True,
            placeholder="e.g., 28491-F or CLERK-02",
        ),
        _builtin_field(
            "rank",
            "Rank / Designation",
            FormFieldInputType.TEXT,
            "operator_account",
            1,
            is_required=True,
            placeholder="e.g., Wg Cdr, Sgt, Admin",
        ),
        _builtin_field(
            "full_name",
            "Full Name",
            FormFieldInputType.TEXT,
            "operator_account",
            2,
            is_core_locked=True,
        ),
        _builtin_field(
            "role",
            "Station Access Role",
            FormFieldInputType.DROPDOWN,
            "operator_account",
            3,
            is_core_locked=True,
            options=[
                _opt(SystemRole.PASS_AUTHORIZER.value, "Verifier — Pass Authorizing Officer"),
                _opt(SystemRole.DATA_FEEDER.value, "Normal User — Pass Section Clerk"),
                _opt(SystemRole.GATE_SENTRY.value, "Gate Sentry — Entry/Exit Verification"),
                _opt(SystemRole.COMMAND_VIEWER.value, "Viewer — Command Read-Only"),
                _opt(SystemRole.MASTER_ADMIN.value, "Admin — Station Master Admin"),
            ],
            default_value=SystemRole.PASS_AUTHORIZER.value,
        ),
        _builtin_field(
            "password",
            "Initial Login Password",
            FormFieldInputType.TEXT,
            "operator_account",
            4,
            is_core_locked=True,
        ),
        _builtin_field(
            "can_approve_passes",
            "Authorized to Approve Passes (Biometric Seal)",
            FormFieldInputType.BOOLEAN,
            "frt_biometrics",
            0,
            default_value=True,
        ),
        _builtin_field(
            "enroll_on_frt",
            "Allocate Pass Desk FRT PIN",
            FormFieldInputType.BOOLEAN,
            "frt_biometrics",
            1,
            default_value=True,
        ),
    ]
    return (
        "Station Operator / User Registration",
        "User & Operator Registration Form",
        "System operators, verifiers, data feeders, and gate sentries",
        None,
        FormTemplateSchemaPayload(sections=sections, fields=fields),
    )


def build_default_template_specs() -> dict[
    FormTargetScope,
    tuple[str, str, str, StationCategory | None, FormTemplateSchemaPayload],
]:
    """Return canonical default titles, labels, and field schemas for all 8 base forms."""
    return {
        FormTargetScope.PASS_MASTER_PERSONNEL: _default_pass_master_personnel(),
        FormTargetScope.PASS_DEPENDENT_FAMILY: _default_pass_dependent_family(),
        FormTargetScope.PASS_DOMESTIC_AND_GUEST: _default_pass_domestic_and_guest(),
        FormTargetScope.PASS_CONTRACTOR_INSTITUTIONAL: _default_pass_contractor(),
        FormTargetScope.PASS_SCHOOL_AND_VETERAN: _default_pass_school_veteran(),
        FormTargetScope.VEHICLE_ENROLLMENT: _default_vehicle_enrollment(),
        FormTargetScope.VISITOR_PASS: _default_visitor_pass(),
        FormTargetScope.OPERATOR_REGISTRATION: _default_operator_registration(),
    }


def _assert_dpdp_safe_mapping(mapping: Mapping[str, Any]) -> None:
    for raw_k, val in mapping.items():
        key_lower = str(raw_k).lower()
        if any(word in key_lower for word in _SENSITIVE_WORDS):
            raise FormTemplateValidationError(
                f"Field key {raw_k!r} violates DPDP-23 data minimization."
            )
        if isinstance(val, str):
            digits = "".join(ch for ch in val if ch.isdigit())
            if len(digits) == 12 and "aadhaar" in val.lower():
                raise FormTemplateValidationError(
                    "Submitted metadata contains forbidden national ID digits."
                )


def _extract_attachment_id(raw_val: Any) -> UUID | None:
    if isinstance(raw_val, UUID):
        return raw_val
    if isinstance(raw_val, str) and raw_val.strip():
        try:
            return UUID(raw_val.strip())
        except ValueError:
            return None
    if isinstance(raw_val, Mapping):
        att_raw = raw_val.get("attachment_id")
        if isinstance(att_raw, str) and att_raw.strip():
            try:
                return UUID(att_raw.strip())
            except ValueError:
                return None
    return None


class FormTemplateService:
    """Manages customizable form templates, validations, and AES-256-GCM field attachments."""

    def __init__(self, *, vault: CryptoVault, audit_service: AuditService) -> None:
        self._vault = vault
        self._audit_service = audit_service

    @staticmethod
    def _to_response(row: DynamicFormTemplate) -> FormTemplateResponse:
        schema = FormTemplateSchemaPayload.model_validate(row.schema_json)
        return FormTemplateResponse(
            id=row.id,
            template_key=row.template_key,
            base_target=row.base_target,
            is_builtin_default=row.is_builtin_default,
            title=row.title,
            form_type_label=row.form_type_label,
            description=row.description,
            default_station_category=row.default_station_category,
            is_active=row.is_active,
            version_no=row.version_no,
            schema_payload=schema,
            updated_by_service_no=row.updated_by_service_no,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )

    @staticmethod
    def _to_version_response(row: DynamicFormTemplateVersion) -> FormTemplateVersionResponse:
        return FormTemplateVersionResponse(
            id=row.id,
            template_key=row.template_key,
            version_no=row.version_no,
            title=row.title,
            form_type_label=row.form_type_label,
            description=row.description,
            schema_payload=FormTemplateSchemaPayload.model_validate(row.schema_json),
            change_summary=row.change_summary,
            created_by_service_no=row.created_by_service_no,
            created_at=row.created_at,
        )

    async def ensure_builtin_defaults(self, session: AsyncSession) -> None:
        """Idempotently seed any missing built-in default templates and initial v1 snapshots."""
        existing_keys = set(
            (await session.execute(select(DynamicFormTemplate.template_key))).scalars().all()
        )
        defaults = build_default_template_specs()
        now_utc = datetime.now(UTC)
        added = False
        for scope, (title, type_label, desc, default_cat, schema) in defaults.items():
            key = scope.value
            if key in existing_keys:
                continue
            schema_dict = schema.model_dump(mode="json")
            tpl = DynamicFormTemplate(
                template_key=key,
                base_target=scope,
                is_builtin_default=True,
                title=title,
                form_type_label=type_label,
                description=desc,
                default_station_category=default_cat,
                is_active=True,
                version_no=1,
                schema_json=schema_dict,
                updated_by_service_no="SYSTEM_BOOTSTRAP",
                created_at=now_utc,
                updated_at=now_utc,
            )
            ver = DynamicFormTemplateVersion(
                template_key=key,
                version_no=1,
                title=title,
                form_type_label=type_label,
                description=desc,
                schema_json=schema_dict,
                change_summary="Initial default station form template (v1)",
                created_by_service_no="SYSTEM_BOOTSTRAP",
                created_at=now_utc,
            )
            session.add(tpl)
            session.add(ver)
            added = True
        if added:
            await session.flush()

    async def list_templates(
        self,
        session: AsyncSession,
        *,
        base_target: FormTargetScope | None = None,
        active_only: bool = False,
    ) -> list[FormTemplateResponse]:
        """List all configured form templates ordered built-in first, then title."""
        await self.ensure_builtin_defaults(session)
        stmt = select(DynamicFormTemplate)
        if base_target is not None:
            stmt = stmt.where(DynamicFormTemplate.base_target == base_target)
        if active_only:
            stmt = stmt.where(DynamicFormTemplate.is_active.is_(True))
        stmt = stmt.order_by(
            DynamicFormTemplate.is_builtin_default.desc(),
            DynamicFormTemplate.base_target.asc(),
            DynamicFormTemplate.title.asc(),
        )
        rows = (await session.execute(stmt)).scalars().all()
        return [self._to_response(row) for row in rows]

    async def get_template(
        self,
        session: AsyncSession,
        template_key: str,
    ) -> FormTemplateResponse:
        """Fetch a single form template by template_key."""
        await self.ensure_builtin_defaults(session)
        normalized_key = template_key.strip().upper()
        row = (
            await session.execute(
                select(DynamicFormTemplate)
                .where(DynamicFormTemplate.template_key == normalized_key)
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            raise FormTemplateNotFoundError(f"Form template {normalized_key!r} not found")
        return self._to_response(row)

    async def resolve_effective_template(
        self,
        session: AsyncSession,
        *,
        base_target: FormTargetScope,
        template_key: str | None = None,
    ) -> FormTemplateResponse:
        """Resolve an explicit template_key (validating base_target) or return the default."""
        await self.ensure_builtin_defaults(session)
        resolved_key = template_key.strip().upper() if template_key else base_target.value
        tpl = await self.get_template(session, resolved_key)
        if tpl.base_target is not base_target:
            raise FormTemplateValidationError(
                f"Template {tpl.template_key!r} belongs to {tpl.base_target.value}, "
                f"not {base_target.value}"
            )
        if not tpl.is_active:
            raise FormTemplateValidationError(f"Form template {tpl.template_key!r} is inactive")
        return tpl

    async def create_custom_template(
        self,
        session: AsyncSession,
        *,
        payload: FormTemplateCreateRequest,
        actor: OperatorPrincipal,
    ) -> FormTemplateResponse:
        """Create a new Super Admin custom form/pass template cloned or customized from base."""
        await self.ensure_builtin_defaults(session)
        existing = (
            await session.execute(
                select(DynamicFormTemplate.id)
                .where(DynamicFormTemplate.template_key == payload.template_key)
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing is not None:
            raise FormTemplateConflictError(
                f"Form template {payload.template_key!r} already exists"
            )

        base_tpl = await self.get_template(session, payload.base_target.value)
        resolved_schema = payload.schema_payload or base_tpl.schema_payload
        self._assert_core_fields_preserved(
            base_target=payload.base_target,
            candidate=resolved_schema,
        )
        default_cat = payload.default_station_category or base_tpl.default_station_category
        schema_dict = resolved_schema.model_dump(mode="json")
        now_utc = datetime.now(UTC)
        max_prior_ver = (
            await session.execute(
                select(func.max(DynamicFormTemplateVersion.version_no)).where(
                    DynamicFormTemplateVersion.template_key == payload.template_key
                )
            )
        ).scalar_one_or_none()
        initial_version = (int(max_prior_ver) + 1) if max_prior_ver is not None else 1

        row = DynamicFormTemplate(
            template_key=payload.template_key,
            base_target=payload.base_target,
            is_builtin_default=False,
            title=payload.title,
            form_type_label=payload.form_type_label,
            description=payload.description,
            default_station_category=default_cat,
            is_active=payload.is_active,
            version_no=initial_version,
            schema_json=schema_dict,
            updated_by_service_no=actor.service_no,
            created_at=now_utc,
            updated_at=now_utc,
        )
        ver = DynamicFormTemplateVersion(
            template_key=payload.template_key,
            version_no=initial_version,
            title=payload.title,
            form_type_label=payload.form_type_label,
            description=payload.description,
            schema_json=schema_dict,
            change_summary=payload.change_summary,
            created_by_service_no=actor.service_no,
            created_at=now_utc,
        )
        session.add(row)
        session.add(ver)
        await session.flush()

        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="FORM_TEMPLATE_CREATED",
            target_type="dynamic_form_templates",
            target_id=row.template_key,
            after_state={
                "template_key": row.template_key,
                "base_target": row.base_target.value,
                "title": row.title,
                "field_count": len(resolved_schema.fields),
            },
        )
        return self._to_response(row)

    @staticmethod
    def _assert_core_fields_preserved(
        *,
        base_target: FormTargetScope,
        candidate: FormTemplateSchemaPayload,
    ) -> None:
        default_schema = build_default_template_specs()[base_target][4]
        core_keys = {f.field_key for f in default_schema.fields if f.is_core_locked}
        candidate_map = {f.field_key: f for f in candidate.fields}
        for core_key in sorted(core_keys):
            fld = candidate_map.get(core_key)
            if fld is None:
                raise FormTemplateValidationError(
                    f"Core DB/ADMS-locked field {core_key!r} cannot be removed"
                )
            if not fld.is_visible or not fld.is_required:
                raise FormTemplateValidationError(
                    f"Core DB/ADMS-locked field {core_key!r} must remain visible and mandatory"
                )

    async def update_template(
        self,
        session: AsyncSession,
        *,
        template_key: str,
        payload: FormTemplateUpdateRequest,
        actor: OperatorPrincipal,
    ) -> FormTemplateResponse:
        """Save an updated layout/field configuration and append a new template version."""
        await self.ensure_builtin_defaults(session)
        normalized_key = template_key.strip().upper()
        row = (
            await session.execute(
                select(DynamicFormTemplate)
                .where(DynamicFormTemplate.template_key == normalized_key)
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            raise FormTemplateNotFoundError(f"Form template {normalized_key!r} not found")

        before_state = {
            "title": row.title,
            "form_type_label": row.form_type_label,
            "version_no": row.version_no,
            "is_active": row.is_active,
        }

        next_schema = (
            payload.schema_payload
            if payload.schema_payload is not None
            else FormTemplateSchemaPayload.model_validate(row.schema_json)
        )
        self._assert_core_fields_preserved(
            base_target=row.base_target,
            candidate=next_schema,
        )

        if payload.title is not None:
            row.title = payload.title
        if payload.form_type_label is not None:
            row.form_type_label = payload.form_type_label
        if payload.description is not None:
            row.description = payload.description
        if payload.default_station_category is not None:
            row.default_station_category = payload.default_station_category
        if payload.is_active is not None:
            if row.is_builtin_default and not payload.is_active:
                raise FormTemplateValidationError(
                    "Built-in default system templates cannot be deactivated"
                )
            row.is_active = payload.is_active

        now_utc = datetime.now(UTC)
        next_version = row.version_no + 1
        schema_dict = next_schema.model_dump(mode="json")
        row.schema_json = schema_dict
        row.version_no = next_version
        row.updated_by_service_no = actor.service_no
        row.updated_at = now_utc

        ver = DynamicFormTemplateVersion(
            template_key=row.template_key,
            version_no=next_version,
            title=row.title,
            form_type_label=row.form_type_label,
            description=row.description,
            schema_json=schema_dict,
            change_summary=payload.change_summary,
            created_by_service_no=actor.service_no,
            created_at=now_utc,
        )
        session.add(ver)
        await session.flush()

        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="FORM_TEMPLATE_UPDATED",
            target_type="dynamic_form_templates",
            target_id=row.template_key,
            before_state=before_state,
            after_state={
                "title": row.title,
                "form_type_label": row.form_type_label,
                "version_no": row.version_no,
                "is_active": row.is_active,
                "visible_field_count": sum(1 for f in next_schema.fields if f.is_visible),
            },
        )
        return self._to_response(row)

    async def reset_to_default(
        self,
        session: AsyncSession,
        *,
        template_key: str,
        actor: OperatorPrincipal,
    ) -> FormTemplateResponse:
        """Restore a template to its base target's default sections and fields."""
        tpl = await self.get_template(session, template_key)
        title, type_label, desc, default_cat, default_schema = build_default_template_specs()[
            tpl.base_target
        ]
        return await self.update_template(
            session,
            template_key=tpl.template_key,
            payload=FormTemplateUpdateRequest(
                title=title if tpl.is_builtin_default else tpl.title,
                form_type_label=type_label if tpl.is_builtin_default else tpl.form_type_label,
                description=desc if tpl.is_builtin_default else tpl.description,
                default_station_category=default_cat,
                schema_payload=default_schema,
                change_summary="Reset form layout and fields to factory defaults",
            ),
            actor=actor,
        )

    async def delete_custom_template(
        self,
        session: AsyncSession,
        *,
        template_key: str,
        actor: OperatorPrincipal,
    ) -> FormTemplateDeleteResponse:
        """Delete a Super Admin-created custom form template (built-in defaults protected)."""
        await self.ensure_builtin_defaults(session)
        normalized_key = template_key.strip().upper()
        row = (
            await session.execute(
                select(DynamicFormTemplate)
                .where(DynamicFormTemplate.template_key == normalized_key)
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            raise FormTemplateNotFoundError(f"Form template {normalized_key!r} not found")
        if row.is_builtin_default:
            raise FormTemplateConflictError(
                f"Built-in system template {normalized_key!r} cannot be deleted (use Reset instead)"
            )
        await session.delete(row)
        await session.flush()
        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="FORM_TEMPLATE_DELETED",
            target_type="dynamic_form_templates",
            target_id=normalized_key,
            before_state={"title": row.title, "base_target": row.base_target.value},
        )
        return FormTemplateDeleteResponse(
            template_key=normalized_key,
            deleted=True,
            detail=f"Custom form template {normalized_key} deleted.",
        )

    async def list_template_versions(
        self,
        session: AsyncSession,
        *,
        template_key: str,
    ) -> list[FormTemplateVersionResponse]:
        """Return append-only version history newest-first for a form template."""
        tpl = await self.get_template(session, template_key)
        rows = (
            (
                await session.execute(
                    select(DynamicFormTemplateVersion)
                    .where(DynamicFormTemplateVersion.template_key == tpl.template_key)
                    .order_by(DynamicFormTemplateVersion.version_no.desc())
                )
            )
            .scalars()
            .all()
        )
        return [self._to_version_response(r) for r in rows]

    async def export_config_bundle(
        self,
        session: AsyncSession,
        *,
        template_key: str | None = None,
        station_code: str = "AFS-SULUR-43WG",
    ) -> FormConfigBundleExport:
        """Export one template or all templates into a portable local backup bundle."""
        templates = (
            [await self.get_template(session, template_key)]
            if template_key
            else await self.list_templates(session)
        )
        items = [
            FormConfigBundleItem(
                template_key=tpl.template_key,
                base_target=tpl.base_target,
                is_builtin_default=tpl.is_builtin_default,
                title=tpl.title,
                form_type_label=tpl.form_type_label,
                description=tpl.description,
                default_station_category=tpl.default_station_category,
                is_active=tpl.is_active,
                version_no=tpl.version_no,
                schema_payload=tpl.schema_payload,
            )
            for tpl in templates
        ]
        return FormConfigBundleExport(
            exported_at_utc=datetime.now(UTC),
            station_code=station_code,
            templates=items,
        )

    async def restore_config_bundle(
        self,
        session: AsyncSession,
        *,
        payload: FormConfigRestoreRequest,
        actor: OperatorPrincipal,
    ) -> FormConfigRestoreResponse:
        """Validate and restore form template configurations from a local JSON backup."""
        await self.ensure_builtin_defaults(session)
        seen_keys: set[str] = set()
        for item in payload.templates:
            if item.template_key in seen_keys:
                raise FormTemplateValidationError(
                    f"Duplicate template_key {item.template_key!r} inside restore bundle"
                )
            seen_keys.add(item.template_key)
            self._assert_core_fields_preserved(
                base_target=item.base_target,
                candidate=item.schema_payload,
            )

        existing_rows = {
            row.template_key: row
            for row in (await session.execute(select(DynamicFormTemplate))).scalars().all()
        }
        restored: list[FormTemplateResponse] = []
        created_count = 0
        updated_count = 0

        for item in payload.templates:
            existing = existing_rows.get(item.template_key)
            if existing is None:
                created = await self.create_custom_template(
                    session,
                    payload=FormTemplateCreateRequest(
                        template_key=item.template_key,
                        base_target=item.base_target,
                        title=item.title,
                        form_type_label=item.form_type_label,
                        description=item.description,
                        default_station_category=item.default_station_category,
                        is_active=item.is_active,
                        schema_payload=item.schema_payload,
                        change_summary=payload.change_summary,
                    ),
                    actor=actor,
                )
                restored.append(created)
                created_count += 1
                continue

            if existing.base_target is not item.base_target:
                raise FormTemplateValidationError(
                    f"Template {item.template_key!r} belongs to {existing.base_target.value}, "
                    f"cannot restore onto {item.base_target.value}"
                )
            updated = await self.update_template(
                session,
                template_key=item.template_key,
                payload=FormTemplateUpdateRequest(
                    title=item.title,
                    form_type_label=item.form_type_label,
                    description=item.description,
                    default_station_category=item.default_station_category,
                    is_active=True if existing.is_builtin_default else item.is_active,
                    schema_payload=item.schema_payload,
                    change_summary=payload.change_summary,
                ),
                actor=actor,
            )
            restored.append(updated)
            updated_count += 1

        restored_keys = [tpl.template_key for tpl in restored]
        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="FORM_CONFIG_RESTORED",
            target_type="dynamic_form_templates",
            target_id=",".join(restored_keys[:10]),
            after_state={
                "restored_count": len(restored),
                "created_count": created_count,
                "updated_count": updated_count,
                "restored_keys": restored_keys,
            },
        )
        return FormConfigRestoreResponse(
            restored_count=len(restored),
            created_count=created_count,
            updated_count=updated_count,
            restored_keys=restored_keys,
            templates=restored,
        )

    @staticmethod
    def _validate_typed_value(
        *,
        fld: FormFieldConfig,
        value: Any,
    ) -> Any:
        ftype = fld.field_type
        if ftype is FormFieldInputType.BOOLEAN:
            if not isinstance(value, bool):
                raise FormTemplateValidationError(
                    f"Field {fld.label!r} ({fld.field_key}) requires a boolean value"
                )
            return value

        if ftype is FormFieldInputType.NUMBER_INT:
            if isinstance(value, bool) or not isinstance(value, int):
                raise FormTemplateValidationError(
                    f"Field {fld.label!r} ({fld.field_key}) requires a whole integer"
                )
            if fld.min_value is not None and value < fld.min_value:
                raise FormTemplateValidationError(f"Field {fld.label!r} must be >= {fld.min_value}")
            if fld.max_value is not None and value > fld.max_value:
                raise FormTemplateValidationError(f"Field {fld.label!r} must be <= {fld.max_value}")
            return value

        if ftype is FormFieldInputType.NUMBER_DECIMAL:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise FormTemplateValidationError(
                    f"Field {fld.label!r} ({fld.field_key}) requires a numeric value"
                )
            num_val = float(value)
            if fld.min_value is not None and num_val < fld.min_value:
                raise FormTemplateValidationError(f"Field {fld.label!r} must be >= {fld.min_value}")
            if fld.max_value is not None and num_val > fld.max_value:
                raise FormTemplateValidationError(f"Field {fld.label!r} must be <= {fld.max_value}")
            return num_val

        if ftype in {FormFieldInputType.FILE_UPLOAD, FormFieldInputType.CAMERA_CAPTURE}:
            att_id = _extract_attachment_id(value)
            if att_id is None:
                raise FormTemplateValidationError(
                    f"Field {fld.label!r} ({fld.field_key}) requires a valid attachment_id"
                )
            return value

        if not isinstance(value, str):
            raise FormTemplateValidationError(
                f"Field {fld.label!r} ({fld.field_key}) must be a text value"
            )
        cleaned = value.strip()
        if not cleaned:
            raise FormTemplateValidationError(
                f"Field {fld.label!r} ({fld.field_key}) must not be blank"
            )
        if fld.max_length is not None and len(cleaned) > fld.max_length:
            raise FormTemplateValidationError(
                f"Field {fld.label!r} exceeds maximum length of {fld.max_length} characters"
            )

        if ftype is FormFieldInputType.ALPHABETIC:
            if _ALPHABETIC_RE.fullmatch(cleaned) is None:
                raise FormTemplateValidationError(
                    f"Field {fld.label!r} allows alphabetic characters only"
                )
        elif ftype is FormFieldInputType.ALPHANUMERIC:
            if _ALPHANUMERIC_RE.fullmatch(cleaned) is None:
                raise FormTemplateValidationError(
                    f"Field {fld.label!r} allows letters, numbers, and - / _ . only"
                )
        elif ftype is FormFieldInputType.PHONE:
            digits_only = "".join(ch for ch in cleaned if ch.isdigit())
            if (
                _PHONE_DIGITS_RE.fullmatch(cleaned) is None
                or len(digits_only) < 7
                or len(digits_only) > 15
            ):
                raise FormTemplateValidationError(
                    f"Field {fld.label!r} requires a valid 7-15 digit phone number"
                )
        elif ftype is FormFieldInputType.DATE:
            try:
                date.fromisoformat(cleaned)
            except ValueError as exc:
                raise FormTemplateValidationError(
                    f"Field {fld.label!r} requires ISO date YYYY-MM-DD"
                ) from exc
        elif ftype is FormFieldInputType.TIME:
            try:
                time.fromisoformat(cleaned)
            except ValueError as exc:
                raise FormTemplateValidationError(
                    f"Field {fld.label!r} requires time HH:MM"
                ) from exc
        elif ftype is FormFieldInputType.DATETIME:
            try:
                datetime.fromisoformat(cleaned.replace("Z", "+00:00"))
            except ValueError as exc:
                raise FormTemplateValidationError(
                    f"Field {fld.label!r} requires ISO datetime YYYY-MM-DDTHH:MM"
                ) from exc
        elif ftype is FormFieldInputType.DROPDOWN and fld.options:
            allowed = {opt.value for opt in fld.options}
            if cleaned not in allowed:
                raise FormTemplateValidationError(
                    f"Field {fld.label!r} must be one of: {', '.join(sorted(allowed))}"
                )

        if fld.regex_pattern is not None and re.fullmatch(fld.regex_pattern, cleaned) is None:
            raise FormTemplateValidationError(
                f"Field {fld.label!r} does not match required pattern"
            )
        return cleaned

    async def validate_submission(
        self,
        session: AsyncSession,
        *,
        base_target: FormTargetScope,
        template_key: str | None,
        builtin_values: Mapping[str, Any],
        custom_metadata: Mapping[str, Any] | None,
        skip_builtin_keys: Sequence[str] = (),
        skip_binary_custom_fields: bool = False,
        entity_id: UUID | None = None,
    ) -> tuple[FormTemplateResponse, dict[str, Any], list[UUID]]:
        """Validate built-in visibility/mandatory overrides and custom fields against template."""
        template = await self.resolve_effective_template(
            session,
            base_target=base_target,
            template_key=template_key,
        )
        raw_meta = dict(custom_metadata or {})
        _assert_dpdp_safe_mapping(raw_meta)

        skip_set = set(skip_builtin_keys)
        cleaned_meta: dict[str, Any] = dict(raw_meta)
        attachment_ids_to_bind: list[UUID] = []

        for fld in template.schema_payload.fields:
            if not fld.is_visible:
                continue
            if fld.source is FormFieldSource.BUILTIN:
                if fld.field_key in skip_set:
                    continue
                val = builtin_values.get(fld.field_key)
                is_missing = val is None or (isinstance(val, str) and not val.strip())
                if is_missing:
                    if fld.is_required:
                        raise FormTemplateValidationError(
                            f"Form template {template.title!r} requires {fld.label!r}"
                        )
                    continue
                if isinstance(val, (str, int, float, bool)) and fld.regex_pattern:
                    if re.fullmatch(fld.regex_pattern, str(val).strip()) is None:
                        raise FormTemplateValidationError(
                            f"Field {fld.label!r} does not match configured format"
                        )
                if _should_validate_builtin_field_value(fld, val):
                    typed_val: Any = val
                    if isinstance(val, str):
                        if fld.field_type is FormFieldInputType.NUMBER_INT:
                            try:
                                typed_val = int(val.strip())
                            except ValueError as exc:
                                raise FormTemplateValidationError(
                                    f"Field {fld.label!r} ({fld.field_key}) requires "
                                    "a whole integer"
                                ) from exc
                        elif fld.field_type is FormFieldInputType.NUMBER_DECIMAL:
                            try:
                                typed_val = float(val.strip())
                            except ValueError as exc:
                                raise FormTemplateValidationError(
                                    f"Field {fld.label!r} ({fld.field_key}) requires "
                                    "a numeric value"
                                ) from exc
                    self._validate_typed_value(fld=fld, value=typed_val)
                continue

            # CUSTOM field
            if skip_binary_custom_fields and fld.field_type in {
                FormFieldInputType.FILE_UPLOAD,
                FormFieldInputType.CAMERA_CAPTURE,
            }:
                continue
            cval = raw_meta.get(fld.field_key)
            is_missing = cval is None or (isinstance(cval, str) and not cval.strip())
            if is_missing:
                if fld.is_required:
                    raise FormTemplateValidationError(
                        f"Missing required custom field {fld.label!r} ({fld.field_key})"
                    )
                cleaned_meta.pop(fld.field_key, None)
                continue

            validated_val = self._validate_typed_value(fld=fld, value=cval)
            if fld.field_type in {
                FormFieldInputType.FILE_UPLOAD,
                FormFieldInputType.CAMERA_CAPTURE,
            }:
                att_id = _extract_attachment_id(validated_val)
                if att_id is None:
                    raise FormTemplateValidationError(
                        f"Invalid attachment reference for {fld.label!r}"
                    )
                att_row = (
                    await session.execute(
                        select(FormFieldAttachment).where(FormFieldAttachment.id == att_id).limit(1)
                    )
                ).scalar_one_or_none()
                if att_row is None:
                    raise FormTemplateValidationError(
                        f"Attachment {att_id} for field {fld.label!r} was not found"
                    )
                if att_row.field_key != fld.field_key:
                    raise FormTemplateValidationError(
                        f"Attachment {att_id} belongs to {att_row.field_key!r}, "
                        f"not {fld.field_key!r}"
                    )
                if att_row.entity_id is not None and att_row.entity_id != entity_id:
                    raise FormTemplateValidationError(
                        f"Attachment {att_id} is already bound to another entity"
                    )
                attachment_ids_to_bind.append(att_row.id)
                cleaned_meta[fld.field_key] = {
                    "attachment_id": str(att_row.id),
                    "filename": att_row.original_filename,
                    "mime_type": att_row.mime_type,
                    "capture_source": att_row.capture_source,
                    "byte_size": att_row.byte_size,
                }
            else:
                cleaned_meta[fld.field_key] = validated_val

        return template, cleaned_meta, attachment_ids_to_bind

    async def bind_attachments_to_entity(
        self,
        session: AsyncSession,
        *,
        attachment_ids: Sequence[UUID],
        target_scope: FormTargetScope,
        entity_id: UUID,
    ) -> None:
        """Bind staged form attachments to the persisted record inside the same transaction."""
        if not attachment_ids:
            return
        rows = (
            (
                await session.execute(
                    select(FormFieldAttachment).where(
                        FormFieldAttachment.id.in_(list(attachment_ids))
                    )
                )
            )
            .scalars()
            .all()
        )
        for row in rows:
            if row.entity_id is not None and row.entity_id != entity_id:
                raise FormTemplateValidationError(
                    f"Attachment {row.id} is already bound to another entity"
                )
            row.target_scope = target_scope
            row.entity_id = entity_id
        await session.flush()

    async def upload_attachment(
        self,
        session: AsyncSession,
        *,
        payload: FormAttachmentUploadRequest,
        actor: OperatorPrincipal,
    ) -> FormAttachmentSummaryResponse:
        """Encrypt and persist a custom field file upload or camera capture."""
        raw_bytes = base64.b64decode(payload.content_b64.encode("ascii"), validate=True)
        if not raw_bytes:
            raise FormTemplateValidationError("Uploaded attachment must not be empty")

        att_id = uuid4()
        sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
        aad_context = f"form_attachment:{payload.target_scope.value}:{att_id}"
        encrypted_b64 = self._vault.encrypt_str(payload.content_b64, aad_context=aad_context)
        now_utc = datetime.now(UTC)

        row = FormFieldAttachment(
            id=att_id,
            target_scope=payload.target_scope,
            entity_id=payload.entity_id,
            field_key=payload.field_key,
            capture_source=payload.capture_source,
            original_filename=payload.original_filename,
            mime_type=payload.mime_type,
            byte_size=len(raw_bytes),
            payload_sha256=sha256_hex,
            content_encrypted=encrypted_b64,
            uploaded_by_service_no=actor.service_no,
            uploaded_at=now_utc,
        )
        session.add(row)
        await session.flush()

        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="FORM_ATTACHMENT_UPLOADED",
            target_type="form_field_attachments",
            target_id=f"{payload.field_key}:{att_id}",
            after_state=scrub_value(
                {
                    "attachment_id": str(att_id),
                    "target_scope": payload.target_scope.value,
                    "entity_id": str(payload.entity_id) if payload.entity_id else None,
                    "field_key": payload.field_key,
                    "capture_source": payload.capture_source,
                    "byte_size": row.byte_size,
                    "payload_sha256": row.payload_sha256,
                }
            ),
        )
        return FormAttachmentSummaryResponse.model_validate(row)

    async def get_attachment_content(
        self,
        session: AsyncSession,
        *,
        attachment_id: UUID,
    ) -> tuple[FormFieldAttachment, bytes]:
        """Decrypt and SHA-256 verify a stored form attachment."""
        row = (
            await session.execute(
                select(FormFieldAttachment).where(FormFieldAttachment.id == attachment_id).limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            raise FormTemplateNotFoundError(f"Form attachment {attachment_id} not found")
        aad_context = f"form_attachment:{row.target_scope.value}:{row.id}"
        plaintext_b64 = self._vault.decrypt_str(row.content_encrypted, aad_context=aad_context)
        raw_bytes = base64.b64decode(plaintext_b64.encode("ascii"), validate=True)
        if hashlib.sha256(raw_bytes).hexdigest() != row.payload_sha256:
            raise FormTemplateValidationError("Form attachment SHA-256 verification failed")
        return (row, raw_bytes)

    async def list_entity_attachments(
        self,
        session: AsyncSession,
        *,
        entity_id: UUID,
    ) -> list[FormAttachmentSummaryResponse]:
        """List non-sensitive metadata for all custom attachments bound to an entity."""
        rows = (
            (
                await session.execute(
                    select(FormFieldAttachment)
                    .where(FormFieldAttachment.entity_id == entity_id)
                    .order_by(FormFieldAttachment.uploaded_at.desc())
                )
            )
            .scalars()
            .all()
        )
        return [FormAttachmentSummaryResponse.model_validate(r) for r in rows]

    async def ensure_default_units(
        self,
        session: AsyncSession,
    ) -> None:
        """Seed station-standard units/squadrons cleanly when the unit catalog is empty."""
        existing = set((await session.execute(select(StationUnitEntry.unit_code))).scalars().all())
        if existing:
            return
        now_utc = datetime.now(UTC)
        for code, display_name, group_name in _DEFAULT_STATION_UNITS:
            session.add(
                StationUnitEntry(
                    unit_code=code,
                    display_name=display_name,
                    parent_group=group_name,
                    is_active=True,
                    created_by_service_no="SYSTEM_BOOTSTRAP",
                    created_at=now_utc,
                )
            )
        await session.flush()

    async def list_units(
        self,
        session: AsyncSession,
        *,
        active_only: bool = True,
    ) -> list[StationUnitResponse]:
        """List station unit/squadron dropdown options ordered alphabetically."""
        await self.ensure_default_units(session)
        stmt = select(StationUnitEntry).order_by(StationUnitEntry.unit_code.asc())
        if active_only:
            stmt = stmt.where(StationUnitEntry.is_active.is_(True))
        rows = (await session.execute(stmt)).scalars().all()
        return [StationUnitResponse.model_validate(r) for r in rows]

    async def add_unit(
        self,
        session: AsyncSession,
        *,
        payload: StationUnitCreateRequest,
        actor: OperatorPrincipal,
    ) -> StationUnitResponse:
        """Create a new station unit/squadron entry persisted for future enrollment dropdowns."""
        await self.ensure_default_units(session)
        existing = (
            await session.execute(
                select(StationUnitEntry)
                .where(StationUnitEntry.unit_code == payload.unit_code)
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing is not None:
            existing.display_name = payload.display_name
            if payload.parent_group is not None:
                existing.parent_group = payload.parent_group
            existing.is_active = True
            await session.flush()
            return StationUnitResponse.model_validate(existing)

        row = StationUnitEntry(
            unit_code=payload.unit_code,
            display_name=payload.display_name,
            parent_group=payload.parent_group,
            is_active=True,
            created_by_service_no=actor.service_no,
            created_at=datetime.now(UTC),
        )
        session.add(row)
        await session.flush()
        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="STATION_UNIT_ADDED",
            target_type="station_unit_catalog",
            target_id=row.unit_code,
            after_state={"unit_code": row.unit_code, "display_name": row.display_name},
        )
        return StationUnitResponse.model_validate(row)

    async def ensure_default_sponsor_types(self, session: AsyncSession) -> None:
        """Seed default Sponsor Classifications cleanly on first access."""
        existing = set(
            (await session.execute(select(StationSponsorTypeEntry.sponsor_code))).scalars().all()
        )
        if existing:
            return
        now_utc = datetime.now(UTC)
        for code, display_name, desc, is_builtin in _DEFAULT_SPONSOR_TYPES:
            session.add(
                StationSponsorTypeEntry(
                    sponsor_code=code,
                    display_name=display_name,
                    description=desc,
                    is_builtin_default=is_builtin,
                    is_active=True,
                    created_by_service_no="SYSTEM_BOOTSTRAP",
                    created_at=now_utc,
                    updated_at=now_utc,
                )
            )
        await session.flush()

    async def list_sponsor_types(
        self,
        session: AsyncSession,
        *,
        active_only: bool = True,
    ) -> list[StationSponsorTypeResponse]:
        """List DB-backed Sponsor Classification options."""
        await self.ensure_default_sponsor_types(session)
        stmt = select(StationSponsorTypeEntry).order_by(
            StationSponsorTypeEntry.is_builtin_default.desc(),
            StationSponsorTypeEntry.display_name.asc(),
        )
        if active_only:
            stmt = stmt.where(StationSponsorTypeEntry.is_active.is_(True))
        rows = (await session.execute(stmt)).scalars().all()
        return [StationSponsorTypeResponse.model_validate(r) for r in rows]

    async def upsert_sponsor_type(
        self,
        session: AsyncSession,
        *,
        payload: StationSponsorTypeCreateRequest,
        actor: OperatorPrincipal,
    ) -> StationSponsorTypeResponse:
        """Create or reactivate a Sponsor Classification option directly in Form Studio."""
        await self.ensure_default_sponsor_types(session)
        code = normalize_sponsor_code(payload.sponsor_code)
        existing = (
            await session.execute(
                select(StationSponsorTypeEntry)
                .where(StationSponsorTypeEntry.sponsor_code == code)
                .limit(1)
            )
        ).scalar_one_or_none()
        now_utc = datetime.now(UTC)
        if existing is not None:
            existing.display_name = payload.display_name
            if payload.description is not None:
                existing.description = payload.description
            existing.is_active = True
            existing.updated_at = now_utc
            await session.flush()
            return StationSponsorTypeResponse.model_validate(existing)

        row = StationSponsorTypeEntry(
            sponsor_code=code,
            display_name=payload.display_name,
            description=payload.description,
            is_builtin_default=False,
            is_active=True,
            created_by_service_no=actor.service_no,
            created_at=now_utc,
            updated_at=now_utc,
        )
        session.add(row)
        await session.flush()
        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="SPONSOR_TYPE_CREATED",
            target_type="station_sponsor_type_catalog",
            target_id=row.sponsor_code,
            after_state={"sponsor_code": row.sponsor_code, "display_name": row.display_name},
        )
        return StationSponsorTypeResponse.model_validate(row)

    async def update_sponsor_type(
        self,
        session: AsyncSession,
        *,
        sponsor_code: str,
        payload: StationSponsorTypeUpdateRequest,
        actor: OperatorPrincipal,
    ) -> StationSponsorTypeResponse:
        """Rename or update an existing Sponsor Classification catalog entry."""
        await self.ensure_default_sponsor_types(session)
        code = normalize_sponsor_code(sponsor_code)
        row = (
            await session.execute(
                select(StationSponsorTypeEntry)
                .where(StationSponsorTypeEntry.sponsor_code == code)
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            raise FormTemplateNotFoundError(f"Sponsor classification {code!r} not found")
        before = {"display_name": row.display_name, "is_active": row.is_active}
        if payload.display_name is not None:
            row.display_name = payload.display_name
        if payload.description is not None:
            row.description = payload.description
        if payload.is_active is not None:
            row.is_active = payload.is_active
        row.updated_at = datetime.now(UTC)
        await session.flush()
        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="SPONSOR_TYPE_UPDATED",
            target_type="station_sponsor_type_catalog",
            target_id=row.sponsor_code,
            before_state=before,
            after_state={"display_name": row.display_name, "is_active": row.is_active},
        )
        return StationSponsorTypeResponse.model_validate(row)

    async def delete_sponsor_type(
        self,
        session: AsyncSession,
        *,
        sponsor_code: str,
        actor: OperatorPrincipal,
    ) -> StationSponsorTypeResponse:
        """Delete or deactivate a Sponsor Classification without DB migrations."""
        await self.ensure_default_sponsor_types(session)
        code = normalize_sponsor_code(sponsor_code)
        row = (
            await session.execute(
                select(StationSponsorTypeEntry)
                .where(StationSponsorTypeEntry.sponsor_code == code)
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            raise FormTemplateNotFoundError(f"Sponsor classification {code!r} not found")
        if code == SponsorType.AF_PERSONNEL.value:
            raise FormTemplateConflictError(
                "AF_PERSONNEL cannot be deleted because fallback system workflows rely on it"
            )
        resp = StationSponsorTypeResponse.model_validate(row)
        await session.delete(row)
        await session.flush()
        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="SPONSOR_TYPE_DELETED",
            target_type="station_sponsor_type_catalog",
            target_id=code,
            before_state={"sponsor_code": code, "display_name": resp.display_name},
        )
        return resp
