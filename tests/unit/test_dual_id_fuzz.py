"""Hypothesis fuzz tests for collision-free dual-ID allocation, ADMS VerifyMode, and USERINFO."""

from __future__ import annotations

import importlib.util
from datetime import UTC, date, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from sqlalchemy import create_engine

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.models.identity import IdentityProfile
from core_server.services.dual_id_allocator import DualIdAllocator
from shared_contracts.enums import (
    ADMS_VERIFY_MODE_MAP,
    EnrollmentModule,
    IdentityStatus,
    PresenceState,
    ResidencyType,
    StationCategory,
    VerificationMethod,
    parse_adms_verify_mode,
)
from shared_contracts.schemas import ApproverStampRecord
from simulators.essl_38_fleet_sim import SimulatedEarthFaceTerminal
from simulators.hardware_echo_probe import create_echo_probe_app
from simulators.station_topology import build_afs_sulur_38_topology


@st.composite
def _mixed_personnel_batch(draw: st.DrawFn) -> list[tuple[str, StationCategory, list[str]]]:
    """Generate mixed 5-digit IAF, 6-digit Civilian, and 9-digit DSC/MES IDs with children."""
    batch_size = draw(st.integers(min_value=3, max_value=12))
    seen_codes: set[str] = set()
    entries: list[tuple[str, StationCategory, list[str]]] = []

    for idx in range(batch_size):
        kind = draw(st.sampled_from(["IAF5", "CIV6", "DSC9", "MES9"]))
        if kind == "IAF5":
            num = draw(st.integers(min_value=10000, max_value=99999))
            code = f"{num}-F"
            category = StationCategory.IAF_SERVING
        elif kind == "CIV6":
            num = draw(st.integers(min_value=100000, max_value=999999))
            code = f"CIV-{num}"
            category = StationCategory.DEFENCE_CIVILIAN
        elif kind == "DSC9":
            num = draw(st.integers(min_value=100000000, max_value=999999999))
            code = f"DSC-{num}"
            category = StationCategory.DSC_PERSONNEL
        else:
            num = draw(st.integers(min_value=100000000, max_value=999999999))
            code = f"MES-{num}"
            category = StationCategory.ALLIED_FORCE_DRDO

        if code in seen_codes:
            code = f"{code}-{idx}"
        seen_codes.add(code)

        child_suffixes = draw(
            st.lists(st.sampled_from(["F", "S", "G", "W"]), min_size=0, max_size=4)
        )
        entries.append((code, category, child_suffixes))

    return entries


def _dummy_stamp_dict() -> dict[str, str]:
    stamp = ApproverStampRecord(
        approver_identity_id=uuid4(),
        approver_service_no="28491-F",
        approver_rank="Wg Cdr",
        approver_full_name="WG CDR SHARMA",
        verify_method=VerificationMethod.FACE,
        device_serial="ESSL-SULUR-001",
        device_display_name="Pass Gate Counter 1",
        approved_at=datetime(2026, 12, 6, 9, 0, 0, tzinfo=UTC),
    )
    return stamp.model_dump(mode="json")


@settings(max_examples=20, deadline=None)
@given(batch=_mixed_personnel_batch())
async def test_hypothesis_dual_id_fuzz_zero_collisions(
    tmp_path_factory: pytest.TempPathFactory,
    batch: list[tuple[str, StationCategory, list[str]]],
) -> None:
    """Fuzz 5-to-9 digit IDs with .F/.S/.G/.W children; guarantee 100% unique pins & codes."""
    work_dir = tmp_path_factory.mktemp("fuzz_dual_id")
    db_path = work_dir / "fuzz.db"
    settings_obj = Settings(
        APP_ENV="test",
        DATABASE_URL=f"sqlite+aiosqlite:///{db_path.as_posix()}",
    )
    infra = InfraManager(settings_obj)
    allocator = DualIdAllocator()
    stamp_json = _dummy_stamp_dict()

    try:
        async with infra.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        allocated_pins: list[int] = []
        allocated_codes: list[str] = []

        async with infra.session_factory() as session:
            for raw_code, category, child_suffixes in batch:
                master_code = allocator.build_master_pass_code(raw_code)
                master_pin = await allocator.allocate_next_device_pin(session)
                assert 100001 <= master_pin <= 2_147_483_647
                allocated_pins.append(master_pin)
                allocated_codes.append(master_code)

                session.add(
                    IdentityProfile(
                        device_pin=master_pin,
                        display_pass_code=master_code,
                        enrollment_module=EnrollmentModule.MASTER_PERSONNEL,
                        category=category,
                        status=IdentityStatus.ACTIVE,
                        service_or_emp_no=master_code,
                        full_name=f"Member {master_code}",
                        residency_type=ResidencyType.INSIDE_QUARTER,
                        valid_from=date(2026, 1, 1),
                        valid_until=date(2028, 12, 31),
                        presence_state=PresenceState.OUTSIDE,
                        created_approver_stamp=stamp_json,
                        enrolled_at_device_serial="ESSL-SULUR-001",
                        enrolled_at_device_name="Pass Gate Counter 1",
                    )
                )
                await session.flush()

                for suffix in child_suffixes:
                    child_code = await allocator.allocate_child_pass_code(
                        session,
                        parent_code=master_code,
                        suffix_letter=suffix,
                    )
                    child_pin = await allocator.allocate_next_device_pin(session)
                    assert 100001 <= child_pin <= 2_147_483_647
                    allocated_pins.append(child_pin)
                    allocated_codes.append(child_code)

                    session.add(
                        IdentityProfile(
                            device_pin=child_pin,
                            display_pass_code=child_code,
                            enrollment_module=EnrollmentModule.DOMESTIC_AND_GUEST,
                            category=StationCategory.DOMESTIC_SERVANT,
                            status=IdentityStatus.ACTIVE,
                            full_name=f"Child {child_code}",
                            residency_type=ResidencyType.OUTSIDE_CIVIL,
                            valid_from=date(2026, 1, 1),
                            valid_until=date(2027, 12, 31),
                            presence_state=PresenceState.OUTSIDE,
                            created_approver_stamp=stamp_json,
                            enrolled_at_device_serial="ESSL-SULUR-001",
                            enrolled_at_device_name="Pass Gate Counter 1",
                        )
                    )
                    await session.flush()

            await session.commit()

        assert len(allocated_pins) == len(set(allocated_pins))
        assert len(allocated_codes) == len(set(allocated_codes))
        assert allocated_pins == list(range(100001, 100001 + len(allocated_pins)))
    finally:
        await infra.close()


async def test_deleted_child_suffix_never_reused_and_allocator_guards(tmp_path: Path) -> None:
    """Deleting/expiring .S1 must advance next allocation to .S2; invalid inputs raise."""
    db_path = tmp_path / "non_reuse.db"
    infra = InfraManager(
        Settings(APP_ENV="test", DATABASE_URL=f"sqlite+aiosqlite:///{db_path.as_posix()}")
    )
    allocator = DualIdAllocator()
    stamp_json = _dummy_stamp_dict()

    try:
        async with infra.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

        async with infra.session_factory() as session:
            pin_1 = await allocator.allocate_next_device_pin(session)
            assert pin_1 == 100001
            s1_code = await allocator.allocate_child_pass_code(
                session,
                parent_code="28491-F",
                suffix_letter="S",
            )
            assert s1_code == "28491-F.S1"

            session.add(
                IdentityProfile(
                    device_pin=pin_1,
                    display_pass_code=s1_code,
                    enrollment_module=EnrollmentModule.DOMESTIC_AND_GUEST,
                    category=StationCategory.DOMESTIC_SERVANT,
                    status=IdentityStatus.SOFT_DELETED,
                    full_name="Deleted Servant",
                    residency_type=ResidencyType.OUTSIDE_CIVIL,
                    valid_from=date(2026, 1, 1),
                    valid_until=date(2026, 12, 31),
                    presence_state=PresenceState.OUTSIDE,
                    created_approver_stamp=stamp_json,
                    enrolled_at_device_serial="ESSL-SULUR-001",
                    enrolled_at_device_name="Pass Gate Counter 1",
                )
            )
            await session.flush()

            s2_code = await allocator.allocate_child_pass_code(
                session,
                parent_code="28491-F",
                suffix_letter="S",
            )
            assert s2_code == "28491-F.S2"

            with pytest.raises(ValueError, match="Unsupported child suffix"):
                await allocator.allocate_child_pass_code(
                    session,
                    parent_code="28491-F",
                    suffix_letter="Z",
                )
            with pytest.raises(ValueError, match="must not be blank"):
                allocator.build_master_pass_code("   ")
            with pytest.raises(ValueError, match="96-character"):
                await allocator.allocate_child_pass_code(
                    session,
                    parent_code="A" * 95,
                    suffix_letter="F",
                )
    finally:
        await infra.close()


def test_adms_verify_mode_mapping_and_userinfo_formatter() -> None:
    """Verify verified ZAM70-NF70VA VerifyMode codes and to_adms_userinfo_command formatting."""
    assert ADMS_VERIFY_MODE_MAP == {
        1: VerificationMethod.FINGERPRINT,
        4: VerificationMethod.RFID_CARD,
        15: VerificationMethod.FACE,
    }
    assert parse_adms_verify_mode(1) is VerificationMethod.FINGERPRINT
    assert parse_adms_verify_mode(4) is VerificationMethod.RFID_CARD
    assert parse_adms_verify_mode(15) is VerificationMethod.FACE

    with pytest.raises(ValueError, match="Unsupported ADMS VerifyMode"):
        parse_adms_verify_mode(99)

    sample_code = "28491-F"
    profile = IdentityProfile(
        device_pin=100002,
        display_pass_code=sample_code,
        enrollment_module=EnrollmentModule.MASTER_PERSONNEL,
        category=StationCategory.IAF_SERVING,
        status=IdentityStatus.ACTIVE,
        service_or_emp_no="28491-F",
        full_name="WG CDR ARJUN SHARMA LONG NAME",
        residency_type=ResidencyType.INSIDE_QUARTER,
        rfid_card_no="998877",
        valid_from=date(2026, 12, 6),
        valid_until=date(2029, 12, 31),
        presence_state=PresenceState.OUTSIDE,
        created_approver_stamp=_dummy_stamp_dict(),
        enrolled_at_device_serial="ESSL-SULUR-001",
        enrolled_at_device_name="Pass Gate Counter 1",
    )
    cmd = profile.to_adms_userinfo_command(7)
    assert cmd == (
        "C:7:DATA UPDATE USERINFO\tPIN=100002\tName=WG CDR ARJUN SHARMA LONG\t"
        "Pri=0\tPasswd=\tCard=998877\tGrp=1\tTZ=0000000100000000\t"
        "StartDatetime=20261206\tEndDatetime=20291231"
    )
    assert profile.to_adms_delete_userinfo_command(8) == "C:8:DATA DELETE USERINFO\tPIN=100002"

    with pytest.raises(ValueError, match="positive 32-bit"):
        profile.to_adms_userinfo_command(0)
    with pytest.raises(ValueError, match="positive 32-bit"):
        profile.to_adms_delete_userinfo_command(0)

    dormant_code = "SCH-KV-01"
    dormant = IdentityProfile(
        device_pin=None,
        display_pass_code=dormant_code,
        enrollment_module=EnrollmentModule.SCHOOL_AND_VETERAN,
        category=StationCategory.SCHOOL_GUARDIAN_STUDENT,
        status=IdentityStatus.ACTIVE,
        full_name="Dormant Student",
        residency_type=ResidencyType.OUTSIDE_CIVIL,
        valid_from=date(2026, 12, 6),
        valid_until=date(2027, 12, 31),
        presence_state=PresenceState.OUTSIDE,
        created_approver_stamp=_dummy_stamp_dict(),
        enrolled_at_device_serial="ESSL-SULUR-001",
        enrolled_at_device_name="Pass Gate Counter 1",
    )
    with pytest.raises(ValueError, match="device_pin"):
        dormant.to_adms_userinfo_command(1)
    with pytest.raises(ValueError, match="device_pin"):
        dormant.to_adms_delete_userinfo_command(1)


async def test_simulator_executes_userinfo_and_aspx_att_dialect(tmp_path: Path) -> None:
    """Verify SimulatedEarthFaceTerminal handles USERINFO (tab & space), .aspx, and -1004."""
    probe_app = create_echo_probe_app(output_path=tmp_path / "att_userinfo.jsonl")
    transport = httpx.ASGITransport(app=probe_app)
    spec = build_afs_sulur_38_topology()[2]

    async with httpx.AsyncClient(transport=transport, base_url="http://probe.local") as client:
        terminal = SimulatedEarthFaceTerminal(
            spec=spec,
            client=client,
            pushver="2.4.1",
            use_aspx=True,
            device_type="att",
        )
        opts = await terminal.handshake()
        assert opts["TimeZone"] == "330"
        ping_resp = await terminal.ping()
        assert ping_resp.status_code == 200

        echo_state = probe_app.state.echo_probe
        # 1. Exact space-after-USERINFO bench format from HHB5262900024
        echo_state.enqueue_command(
            spec.serial_number,
            "C:1:DATA UPDATE USERINFO PIN=100002\tName=BENCH TEST\tPri=0\t"
            "Grp=1\tTZ=0000000100000000\tStartDatetime=20261206\tEndDatetime=20291231",
        )
        # 2. Tab-after-USERINFO format from IdentityProfile.to_adms_userinfo_command
        echo_state.enqueue_command(
            spec.serial_number,
            "C:2:DATA UPDATE USERINFO\tPIN=100003\tName=TAB USER\tPri=0\tPasswd=\t"
            "Card=4455\tGrp=1\tTZ=0000000100000000\tStartDatetime=20261206\tEndDatetime=20291231",
        )
        # 3. DeviceType=att timezone command returns -1004
        echo_state.enqueue_command(
            spec.serial_number,
            "C:3:DATA UPDATE timezone\tTimezoneId=1\tMonTime1=52430550",
        )

        results = await terminal.poll_commands_once()
        assert [r["return_code"] for r in results] == [0, 0, -1004]
        assert terminal.users[100002]["name"] == "BENCH TEST"
        assert terminal.users[100003]["card"] == "4455"

        # 4. Delete both via space and tab USERINFO DELETE syntax
        echo_state.enqueue_command(spec.serial_number, "C:4:DATA DELETE USERINFO PIN=100002")
        echo_state.enqueue_command(spec.serial_number, "C:5:DATA DELETE USERINFO\tPIN=100003")
        echo_state.enqueue_command(spec.serial_number, "C:6:DATA UPDATE USERINFO")
        del_results = await terminal.poll_commands_once()
        assert [r["return_code"] for r in del_results] == [0, 0, -1]
        assert 100002 not in terminal.users
        assert 100003 not in terminal.users


def test_alembic_0002_upgrade_and_downgrade_on_sqlite(tmp_path: Path) -> None:
    """Verify Alembic 0001 + 0002 upgrade and downgrade cleanly on SQLite."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    versions_dir = Path(__file__).resolve().parents[2] / "alembic" / "versions"
    m1_spec = importlib.util.spec_from_file_location(
        "m0001_t04",
        versions_dir / "0001_vault_devices_logs_audit.py",
    )
    m2_spec = importlib.util.spec_from_file_location(
        "m0002_t04",
        versions_dir / "0002_identities_hierarchy_and_permissions.py",
    )
    assert m1_spec is not None and m1_spec.loader is not None
    assert m2_spec is not None and m2_spec.loader is not None
    m1 = importlib.util.module_from_spec(m1_spec)
    m2 = importlib.util.module_from_spec(m2_spec)
    m1_spec.loader.exec_module(m1)
    m2_spec.loader.exec_module(m2)

    engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_0002.db').as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                m1.upgrade()
                m2.upgrade()
                m2.downgrade()
                m1.downgrade()
    finally:
        engine.dispose()
