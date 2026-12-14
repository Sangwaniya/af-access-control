"""Canonical 38-FRT Air Force Station Sulur gate, lane, and handheld topology blueprint."""

from __future__ import annotations

from shared_contracts.enums import DeviceOperationalMode, LaneType
from shared_contracts.schemas import DeviceRegistrySpec

_TopologySlot = tuple[str, str, LaneType, DeviceOperationalMode]

_STATION_BLUEPRINT: tuple[_TopologySlot, ...] = (
    # PASS_SECTION (2 indoor desk units inside G2_MAIN; not a perimeter gate)
    (
        "PASS_SECTION",
        "Pass Section Counter 1",
        LaneType.PASS_COUNTER,
        DeviceOperationalMode.PASS_GATE_ENROLL_IN,
    ),
    (
        "PASS_SECTION",
        "Pass Section Admin Desk",
        LaneType.PASS_COUNTER,
        DeviceOperationalMode.ENROLLMENT_DESK,
    ),
    # G2_MAIN (8 units: 4x FOUR_WHEELER, 2x TWO_WHEELER, 2x PEDESTRIAN)
    (
        "G2_MAIN",
        "Main Gate - Car Lane 1",
        LaneType.FOUR_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G2_MAIN",
        "Main Gate - Car Lane 2",
        LaneType.FOUR_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G2_MAIN",
        "Main Gate - Car Lane 3",
        LaneType.FOUR_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G2_MAIN",
        "Main Gate - Car Lane 4",
        LaneType.FOUR_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G2_MAIN",
        "Main Gate - Two Wheeler Lane 1",
        LaneType.TWO_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G2_MAIN",
        "Main Gate - Two Wheeler Lane 2",
        LaneType.TWO_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G2_MAIN",
        "Main Gate - Pedestrian Lane 1",
        LaneType.PEDESTRIAN,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G2_MAIN",
        "Main Gate - Pedestrian Lane 2",
        LaneType.PEDESTRIAN,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    # G3_KADAMPADI (1 unit)
    (
        "G3_KADAMPADI",
        "Kadampadi Shared Gate",
        LaneType.PEDESTRIAN,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    # G4_KV_SCHOOL (3 units)
    (
        "G4_KV_SCHOOL",
        "KV School Gate - Pedestrian Lane",
        LaneType.PEDESTRIAN,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G4_KV_SCHOOL",
        "KV School Gate - Two Wheeler Lane",
        LaneType.TWO_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G4_KV_SCHOOL",
        "KV School Gate - Car Lane",
        LaneType.FOUR_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    # G5_TECH (8 units: Technical Area Car/Bike/Pedestrian lanes)
    (
        "G5_TECH",
        "Technical Area Gate - Car Lane 1",
        LaneType.FOUR_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G5_TECH",
        "Technical Area Gate - Car Lane 2",
        LaneType.FOUR_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G5_TECH",
        "Technical Area Gate - Car Lane 3",
        LaneType.FOUR_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G5_TECH",
        "Technical Area Gate - Car Lane 4",
        LaneType.FOUR_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G5_TECH",
        "Technical Area Gate - Two Wheeler Lane 1",
        LaneType.TWO_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G5_TECH",
        "Technical Area Gate - Two Wheeler Lane 2",
        LaneType.TWO_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G5_TECH",
        "Technical Area Gate - Pedestrian Lane 1",
        LaneType.PEDESTRIAN,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G5_TECH",
        "Technical Area Gate - Pedestrian Lane 2",
        LaneType.PEDESTRIAN,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    # G6_WELFARE (3 units: Welfare / URC / ECHS lanes)
    (
        "G6_WELFARE",
        "Welfare Complex Gate Lane",
        LaneType.PEDESTRIAN,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G6_WELFARE",
        "URC Canteen Gate Lane",
        LaneType.TWO_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    (
        "G6_WELFARE",
        "ECHS Polyclinic Gate Lane",
        LaneType.FOUR_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    # G7_TARANG (1 unit) — highway-to-Technical Area normal bidirectional gate
    (
        "G7_TARANG",
        "Tarang Shakti Gate (Tech Direct)",
        LaneType.FOUR_WHEELER,
        DeviceOperationalMode.BIDIRECTIONAL_GATE,
    ),
    # Gate-Assigned QRT Roaming Handhelds (12 units distributed across G1-G7 perimeter gates)
    *(
        (
            (
                "G5_TECH",
                "G2_MAIN",
                "G1_TRICHY",
                "G3_KADAMPADI",
                "G4_KV_SCHOOL",
                "G6_WELFARE",
                "G7_TARANG",
            )[(idx - 1) % 7],
            f"DSC QRT Handheld {idx:02d}",
            LaneType.QRT_MOBILE,
            DeviceOperationalMode.HANDHELD_ROAMING,
        )
        for idx in range(1, 13)
    ),
)


def build_afs_sulur_38_topology() -> list[DeviceRegistrySpec]:
    """Return the canonical 38-FRT AFS Sulur topology with unique SNs and MACs."""
    return [
        DeviceRegistrySpec(
            serial_number=f"ESSL-SULUR-{idx:03d}",
            mac_address=f"02:43:53:00:00:{idx:02X}",
            display_name=display_name,
            gate_id=gate_id,
            lane_type=lane_type,
            operational_mode=operational_mode,
            duplicate_cooldown_sec=60,
        )
        for idx, (gate_id, display_name, lane_type, operational_mode) in enumerate(
            _STATION_BLUEPRINT,
            start=1,
        )
    ]
