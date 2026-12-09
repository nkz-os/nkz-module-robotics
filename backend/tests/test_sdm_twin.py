"""Unit tests and SDM example parity checks for sdm_twin builders."""

import json
from pathlib import Path

from app.services.sdm_twin import (
    build_machine_example,
    build_machine_live_attrs,
    build_operation_attrs,
    build_operation_entity,
    map_operation_status,
    map_operation_type,
    operation_entity_id,
)
from app.services.zenoh_link import RobotLive

TENANT = "acme"
UUID = "3f1c2a9e-7b4d-4c1e-9a2b-1d2e3f4a5b6c"
EXAMPLES_DIR = Path(__file__).resolve().parents[2] / "sdm-examples"


def _sample_robot() -> RobotLive:
    return RobotLive(
        tenant_id=TENANT,
        device_uuid=UUID,
        telemetry={
            "battery_pct": 87.5,
            "heading_deg": 245.4,
            "lat": 42.8125,
            "lon": -1.6458,
            "lin_x": 0.95,
            "ang_z": 0.02,
            "speed_kmh": 3.42,
            "ts": 1765267200.0,
        },
        telemetry_at=1765267200.0,
        heartbeat_at=1765267200.0,
        vitals_age_ms=120,
        mode="MISSION",
        mode_at=1765267195.0,
        updated_at=1765267200.0,
    )


def _sample_mission_status() -> dict:
    return {
        "ts": 1765269000.0,
        "service_state": "COMPLETED",
        "parcel_id": f"urn:ngsi-ld:AgriParcel:{TENANT}:parcel-001",
        "mission": {"mission_id": "spray-001"},
        "implement_id": "mister",
        "work_fsm": "TRANSPORT",
        "as_applied": {
            "mission_id": "spray-001",
            "implement_id": "mister",
            "total_distance_m": 840.2,
            "total_area_m2": 1260.3,
            "mean_vra_pct": 68.5,
            "active_seconds": 910.0,
            "zones": {"zone-a": {"distance_m": 840.2, "area_m2": 1260.3, "mean_vra_pct": 68.5}},
        },
    }


def test_battery_level_scaled_and_clamped_to_sdm_unit_interval():
    r = _sample_robot()
    r.telemetry["battery_pct"] = 105.0
    attrs = build_machine_live_attrs(r, now=1765267201.0)
    assert attrs["batteryLevel"]["value"] == 1.0
    r.telemetry["battery_pct"] = -4.0
    assert build_machine_live_attrs(r, now=1765267201.0)["batteryLevel"]["value"] == 0.0
    r.telemetry["battery_pct"] = 87.5
    assert build_machine_live_attrs(r, now=1765267201.0)["batteryLevel"]["value"] == 0.875


def test_speed_uses_mts_si_and_falls_back_to_speed_kmh():
    r = _sample_robot()
    attrs = build_machine_live_attrs(r, now=1765267201.0)
    assert attrs["speed"]["value"] == 0.95 and attrs["speed"]["unitCode"] == "MTS"
    del r.telemetry["lin_x"]
    attrs2 = build_machine_live_attrs(r, now=1765267201.0)
    assert attrs2["speed"]["value"] == 0.95 and attrs2["speed"]["unitCode"] == "MTS"


def test_connectivity_status_reflects_online_window():
    r = _sample_robot()
    assert build_machine_live_attrs(r, now=1765267202.0)["connectivityStatus"]["value"] == "online"
    assert build_machine_live_attrs(r, now=1765267220.0)["connectivityStatus"]["value"] == "offline"


def test_operation_mapping_enforces_strict_sdm_enums():
    assert map_operation_status({"service_state": "MISSION_ACTIVE"}) == ("ongoing", None)
    assert map_operation_status({"service_state": "COMPLETED"}) == ("finished", "ok")
    assert map_operation_status({"service_state": "CANCELLED"}) == ("cancelled", "aborted")
    assert map_operation_status({"service_state": "FAULT"}) == ("cancelled", "failed")
    assert map_operation_status({"work_fsm": "ESTOP_SAFE"}) == ("cancelled", "failed")
    assert map_operation_status({"service_state": "IDLE"}) == (None, None)

    assert map_operation_type({"implement_id": "mister"}) == "pesticide"
    assert map_operation_type({"implement_id": "00104"}) == "pesticide"
    assert map_operation_type({"implement_id": "fertilizer"}) == "fertiliser"
    assert map_operation_type({"implement_id": "lidar"}) == "inspection"
    assert map_operation_type({"implement_id": "seeder"}) == "other"


def test_operation_never_fabricated_without_parcel_or_operation_id():
    assert operation_entity_id(TENANT, UUID, {"service_state": "RTL_ACTIVE"}) == (None, False)
    assert build_operation_entity(TENANT, UUID, {"service_state": "RTL_ACTIVE"}, now=100.0) is None
    assert build_operation_attrs(TENANT, UUID, {"service_state": "IDLE"}, now=100.0) is None


def test_sdm_examples_match_builders():
    machine = build_machine_example(TENANT, UUID, _sample_robot(), now=1765267201.0, display_name="Tartalo-01")
    op = build_operation_entity(
        TENANT, UUID, _sample_mission_status(), now=1765269000.0, started_at=1765267200.0,
    )
    assert op is not None
    assert json.loads((EXAMPLES_DIR / "ManufacturingMachine.json").read_text()) == machine
    assert json.loads((EXAMPLES_DIR / "AgriParcelOperation.json").read_text()) == op


async def test_reconciler_twin_and_operation_sync_without_db():
    from types import SimpleNamespace

    import httpx
    import respx
    from nkz_platform_sdk import OrionClient

    from app.services import reconciler
    from app.services.zenoh_link import LiveState

    orion_url = "http://orion-test:1026"
    state = LiveState()
    svc = SimpleNamespace(
        settings=SimpleNamespace(location_sync_seconds=30),
        link=SimpleNamespace(state=state),
        orion=lambda tenant: OrionClient(
            tenant, base_url=orion_url, context_url="http://gateway/ngsi-ld-context.json",
        ),
    )

    last_twin: dict = {}
    op_state: dict = {}
    with respx.mock(assert_all_called=False) as r:
        attrs_ep = r.post(url__regex=rf"{orion_url}/ngsi-ld/v1/entities/.*/attrs").mock(
            return_value=httpx.Response(204),
        )
        upsert_ep = r.post(f"{orion_url}/ngsi-ld/v1/entityOperations/upsert").mock(
            return_value=httpx.Response(201, json=[]),
        )

        # 1. Twin sync throttled + immediate flush on mode transition
        state.apply(
            f"nkz/{TENANT}/{UUID}/telemetry",
            json.dumps({"battery_pct": 80.0, "heading_deg": 45.0, "lat": 42.5, "lon": -1.6,
                        "lin_x": 1.0, "ang_z": 0.0, "speed_kmh": 3.6, "ts": 100.0}).encode(),
            now=100.0,
        )
        state.apply(f"nkz/{TENANT}/{UUID}/heartbeat", b'{"vitals_age_ms": 100}', now=100.0)
        assert await reconciler.sync_twins_once(svc, last_twin, now=100.0) == 1
        twin_body = json.loads(attrs_ep.calls.last.request.content)
        assert twin_body["batteryLevel"]["value"] == 0.8
        assert twin_body["speed"]["value"] == 1.0 and twin_body["speed"]["unitCode"] == "MTS"
        assert twin_body["connectivityStatus"]["value"] == "online"

        # Within 30 s window with fresh heartbeat and no state change -> throttled
        state.apply(f"nkz/{TENANT}/{UUID}/heartbeat", b'{"vitals_age_ms": 100}', now=109.0)
        assert await reconciler.sync_twins_once(svc, last_twin, now=110.0) == 0

        # Mode change -> flushed immediately past MIN_STATE_FLUSH_S
        state.apply(f"nkz/{TENANT}/{UUID}/mode", b'{"value": "RECOVERY"}', now=112.0)
        assert await reconciler.sync_twins_once(svc, last_twin, now=112.0) == 1
        assert json.loads(attrs_ep.calls.last.request.content)["status"]["value"] == "RECOVERY"

        # Heartbeat expires (> 5 s) -> online->offline flushed immediately
        assert await reconciler.sync_twins_once(svc, last_twin, now=120.0) == 1
        assert json.loads(attrs_ep.calls.last.request.content)["connectivityStatus"]["value"] == "offline"

        # 2. Operation sync: ad-hoc RTL without parcel_id -> skipped (no mock)
        state.apply(
            f"nkz/{TENANT}/{UUID}/mission/status",
            json.dumps({"ts": 115.0, "service_state": "RTL_ACTIVE"}).encode(),
            now=115.0,
        )
        assert await reconciler.sync_operations_once(svc, op_state, now=115.0) == 0

        # 3. Operation sync: parcel mission -> creates SDM AgriParcelOperation, then closes once
        state.apply(
            f"nkz/{TENANT}/{UUID}/mission/status",
            json.dumps({
                "ts": 120.0,
                "service_state": "MISSION_ACTIVE",
                "parcel_id": f"urn:ngsi-ld:AgriParcel:{TENANT}:p1",
                "mission": {"mission_id": "m-99"},
                "implement_id": "mister",
                "as_applied": {"total_area_m2": 500.0, "mean_vra_pct": 80.0},
            }).encode(),
            now=120.0,
        )
        assert await reconciler.sync_operations_once(svc, op_state, now=120.0) == 1
        created = json.loads(upsert_ep.calls.last.request.content)[0]
        assert created["type"] == "AgriParcelOperation"
        assert created["status"]["value"] == "ongoing"
        assert created["operationType"]["value"] == "pesticide"
        assert created["surface"]["value"] == 500.0 and created["dosisAplicada"]["value"] == 80.0

        state.apply(
            f"nkz/{TENANT}/{UUID}/mission/status",
            json.dumps({
                "ts": 150.0,
                "service_state": "COMPLETED",
                "parcel_id": f"urn:ngsi-ld:AgriParcel:{TENANT}:p1",
                "mission": {"mission_id": "m-99"},
                "implement_id": "mister",
                "as_applied": {"total_area_m2": 1000.0, "mean_vra_pct": 78.5},
            }).encode(),
            now=150.0,
        )
        assert await reconciler.sync_operations_once(svc, op_state, now=150.0) == 1
        closed = json.loads(attrs_ep.calls.last.request.content)
        assert closed["status"]["value"] == "finished" and closed["result"]["value"] == "ok"
        assert "endedAt" in closed
        # Terminal state already written -> idempotent no-op
        assert await reconciler.sync_operations_once(svc, op_state, now=300.0) == 0
