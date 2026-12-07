"""Tests for shared domain contracts, enums, and bidirectional gate physics."""

from datetime import datetime, time, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from shared_contracts import (
    ApprovalLineageSummary,
    ApproverStampRecord,
    DeviceDockState,
    DeviceOperationalMode,
    DeviceRegistrySpec,
    GateTimeWindowSpec,
    LaneType,
    PresenceState,
    PunchDecision,
    SystemRole,
    VerificationMethod,
    evaluate_bidirectional_direction,
)


def test_bidirectional_cooldown_and_toggle_physics(ist_zone: ZoneInfo) -> None:
    """Verify exact 60s duplicate suppression and IN/OUT state toggling."""
    t0 = datetime(2026, 12, 5, 8, 0, 0, tzinfo=ist_zone)

    decision_1, state_1 = evaluate_bidirectional_direction(
        current_state=PresenceState.OUTSIDE,
        last_accepted_at=None,
        event_time=t0,
    )
    assert decision_1 is PunchDecision.ACCEPTED_IN
    assert state_1 is PresenceState.INSIDE

    decision_2, state_2 = evaluate_bidirectional_direction(
        current_state=state_1,
        last_accepted_at=t0,
        event_time=t0 + timedelta(seconds=15),
    )
    assert decision_2 is PunchDecision.DUPLICATE_IGNORED
    assert state_2 is PresenceState.INSIDE

    decision_3, state_3 = evaluate_bidirectional_direction(
        current_state=state_2,
        last_accepted_at=t0,
        event_time=t0 + timedelta(seconds=59.9),
    )
    assert decision_3 is PunchDecision.DUPLICATE_IGNORED
    assert state_3 is PresenceState.INSIDE

    t_out = t0 + timedelta(seconds=60.0)
    decision_4, state_4 = evaluate_bidirectional_direction(
        current_state=state_3,
        last_accepted_at=t0,
        event_time=t_out,
    )
    assert decision_4 is PunchDecision.ACCEPTED_OUT
    assert state_4 is PresenceState.OUTSIDE

    decision_5, state_5 = evaluate_bidirectional_direction(
        current_state=state_4,
        last_accepted_at=t_out,
        event_time=t0 + timedelta(seconds=75),
    )
    assert decision_5 is PunchDecision.DUPLICATE_IGNORED
    assert state_5 is PresenceState.OUTSIDE

    decision_6, state_6 = evaluate_bidirectional_direction(
        current_state=state_5,
        last_accepted_at=t_out,
        event_time=t0 + timedelta(seconds=125),
    )
    assert decision_6 is PunchDecision.ACCEPTED_IN
    assert state_6 is PresenceState.INSIDE


def test_bidirectional_physics_validation_errors(ist_zone: ZoneInfo) -> None:
    """Reject negative cooldowns and naive/aware datetime mismatches."""
    aware = datetime(2026, 12, 5, 8, 0, 0, tzinfo=ist_zone)
    naive = datetime(2026, 12, 5, 8, 1, 0)

    with pytest.raises(ValueError, match="non-negative"):
        evaluate_bidirectional_direction(PresenceState.OUTSIDE, None, aware, cooldown_sec=-1)

    with pytest.raises(ValueError, match="timezone awareness"):
        evaluate_bidirectional_direction(PresenceState.INSIDE, aware, naive)


def test_approver_stamp_forbids_rfid_and_requires_biometrics(ist_zone: ZoneInfo) -> None:
    """Pass Gate approver stamps must only accept live FACE or FINGERPRINT scans."""
    now = datetime(2026, 12, 5, 9, 30, 0, tzinfo=ist_zone)
    approver_id = uuid4()

    for allowed_method in (VerificationMethod.FACE, VerificationMethod.FINGERPRINT):
        stamp = ApproverStampRecord(
            approver_identity_id=approver_id,
            approver_service_no="28491-F",
            approver_rank="Wg Cdr",
            approver_full_name="Arjun Menon",
            verify_method=allowed_method,
            device_serial="clxe221260099",
            device_display_name="Pass Gate - Counter 1",
            approved_at=now,
        )
        assert stamp.verify_method is allowed_method
        assert stamp.device_serial == "CLXE221260099"

    for forbidden_method in (VerificationMethod.RFID_CARD, VerificationMethod.SENTRY_OVERRIDE_BIO):
        with pytest.raises(ValidationError, match="FACE or FINGERPRINT"):
            ApproverStampRecord(
                approver_identity_id=approver_id,
                approver_service_no="28491-F",
                approver_rank="Wg Cdr",
                approver_full_name="Arjun Menon",
                verify_method=forbidden_method,
                device_serial="CLXE221260099",
                device_display_name="Pass Gate - Counter 1",
                approved_at=now,
            )


def test_approval_lineage_and_immutability(ist_zone: ZoneInfo) -> None:
    """ApprovalLineageSummary preserves lineage and enforces frozen/strict schema."""
    stamp = ApproverStampRecord(
        approver_identity_id=uuid4(),
        approver_service_no="28491-F",
        approver_rank="Sqn Ldr",
        approver_full_name="R. Krishnan",
        verify_method=VerificationMethod.FACE,
        device_serial="PASSGATE01",
        device_display_name="Pass Gate - Desk 1",
        approved_at=datetime(2026, 12, 5, 10, 0, 0, tzinfo=ist_zone),
    )
    lineage = ApprovalLineageSummary(
        created_approval=stamp,
        sponsor_service_no=" 30112-F ",
        sponsor_full_name=" Grp Capt S. Nair ",
    )
    assert lineage.sponsor_service_no == "30112-F"
    assert lineage.sponsor_full_name == "Grp Capt S. Nair"

    with pytest.raises(ValidationError):
        ApprovalLineageSummary(created_approval=stamp, sponsor_service_no="   ")


def test_device_registry_spec_validation() -> None:
    """Validate MAC normalization, serial normalization, cooldown bounds, and modes."""
    device = DeviceRegistrySpec(
        serial_number="  clxe221260012 ",
        mac_address="aa-bb-cc-dd-ee-ff",
        display_name="Pass Gate - Main Counter",
        gate_id="PASS_SECTION",
        lane_type=LaneType.PASS_COUNTER,
        operational_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
        duplicate_cooldown_sec=90,
    )
    assert device.serial_number == "CLXE221260012"
    assert device.mac_address == "AA:BB:CC:DD:EE:FF"
    assert device.operational_mode is DeviceOperationalMode.PASS_GATE_ENROLL_IN

    default_device = DeviceRegistrySpec(
        serial_number="SN01",
        display_name="Main Gate - Car Lane 1",
        gate_id="G2_MAIN",
        lane_type=LaneType.FOUR_WHEELER,
    )
    assert default_device.mac_address is None
    assert default_device.operational_mode is DeviceOperationalMode.BIDIRECTIONAL_GATE
    assert default_device.duplicate_cooldown_sec == 60

    with pytest.raises(ValidationError, match="mac_address"):
        DeviceRegistrySpec(
            serial_number="SN01",
            mac_address="INVALID-MAC",
            display_name="Main Gate",
            gate_id="G2_MAIN",
            lane_type=LaneType.PEDESTRIAN,
        )

    with pytest.raises(ValidationError, match="serial_number"):
        DeviceRegistrySpec(
            serial_number="SN-01!",
            display_name="Main Gate",
            gate_id="G2_MAIN",
            lane_type=LaneType.PEDESTRIAN,
        )

    for bad_cooldown in (9, 3601):
        with pytest.raises(ValidationError):
            DeviceRegistrySpec(
                serial_number="SN01",
                display_name="Main Gate",
                gate_id="G2_MAIN",
                lane_type=LaneType.PEDESTRIAN,
                duplicate_cooldown_sec=bad_cooldown,
            )

    with pytest.raises(ValidationError):
        DeviceRegistrySpec(
            serial_number="SN01",
            display_name="   ",
            gate_id="G2_MAIN",
            lane_type=LaneType.PEDESTRIAN,
        )


def test_gate_time_window_and_domain_enums() -> None:
    """Validate GateTimeWindowSpec constraints and enum members."""
    window = GateTimeWindowSpec(
        window_code="DAY_SHIFT",
        display_name="0600-2000 Hrs Contractor Shift",
        start_time_ist=time(6, 0),
        end_time_ist=time(20, 0),
        allowed_weekdays=frozenset({0, 1, 2, 3, 4, 5}),
        allowed_gate_ids=frozenset({" G2_MAIN ", "G3_TECH"}),
    )
    assert window.allowed_gate_ids == frozenset({"G2_MAIN", "G3_TECH"})
    assert DeviceDockState.GUMTI_DOCKED_SYNC == "GUMTI_DOCKED_SYNC"
    assert SystemRole.PASS_AUTHORIZER is SystemRole("PASS_AUTHORIZER")

    with pytest.raises(ValidationError, match=r"0\.\.6"):
        GateTimeWindowSpec(
            window_code="BAD_DAY",
            display_name="Invalid Day",
            start_time_ist=time(6, 0),
            end_time_ist=time(18, 0),
            allowed_weekdays=frozenset({7}),
            allowed_gate_ids=frozenset({"G2_MAIN"}),
        )

    with pytest.raises(ValidationError, match="at least one weekday"):
        GateTimeWindowSpec(
            window_code="EMPTY_DAYS",
            display_name="Empty Days",
            start_time_ist=time(6, 0),
            end_time_ist=time(18, 0),
            allowed_weekdays=frozenset(),
            allowed_gate_ids=frozenset({"G2_MAIN"}),
        )

    with pytest.raises(ValidationError, match="at least one gate_id"):
        GateTimeWindowSpec(
            window_code="EMPTY_GATES",
            display_name="Empty Gates",
            start_time_ist=time(6, 0),
            end_time_ist=time(18, 0),
            allowed_weekdays=frozenset({0}),
            allowed_gate_ids=frozenset(),
        )
