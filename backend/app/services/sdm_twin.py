"""
Pure FIWARE NGSI-LD / Smart Data Models builders for robotics twins and operations.

Every emitted attribute is verified against the platform @context
(nkz/config/ngsi-ld-context.json + NGSI-LD Core v1.6) and the pinned official
JSON Schemas (ManufacturingMachine, AgriParcelOperation).

Key SDM invariants enforced here:
  * ManufacturingMachine.batteryLevel is normalized to [0.0, 1.0] (not 0..100).
  * ManufacturingMachine.speed is reported in SI m/s (unitCode "MTS"); UI computes km/h.
  * AgriParcelOperation uses strict SDM enums:
      status        in {"planned", "ongoing", "finished", "scheduled", "cancelled"}
      result        in {"ok", "aborted", "failed"}
      operationType in {"fertiliser", "inspection", "pesticide", "water", "other"}
  * AgriParcelOperation is NEVER fabricated without a valid parcel_id or existing
    operation_id (no mock hasAgriParcel).
"""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime
from typing import Any

from app.services.zenoh_link import ONLINE_WINDOW_S, VALID_MODES, RobotLive

DATA_PROVIDER = "nkz-module-robotics"

_URN_RE = re.compile(r"^urn:ngsi-ld:[A-Za-z0-9_]+:[A-Za-z0-9_.:-]+$")
_SLUG_RE = re.compile(r"[^a-zA-Z0-9._-]+")

_ACTIVE_STATES = frozenset({
    "ACTIVE", "RUNNING", "MISSION_ACTIVE", "RTL_ACTIVE", "RESUME_ACTIVE",
    "PAUSED", "HOLD", "STARTING", "EXECUTING", "DISPATCHED",
})
_FINISHED_STATES = frozenset({"COMPLETED", "SUCCEEDED", "FINISHED", "DONE"})
_ABORTED_STATES = frozenset({"CANCELLED", "CANCELED", "ABORTED"})
_FAILED_STATES = frozenset({"FAULT", "FAILED", "ERROR", "ESTOP"})
_ACTIVE_WORK_FSM = frozenset({"LOWERING", "WORKING", "STOPPING_WORK", "RAISING"})

_PESTICIDE_HINTS = frozenset({"mister", "sprayer", "00104", "spraying", "pesticide", "phytosanitary"})
_FERTILISER_HINTS = frozenset({"fertiliser", "fertilizer", "spreading", "spreader"})
_WATER_HINTS = frozenset({"irrigation", "water", "watering"})
_INSPECTION_HINTS = frozenset({"inspection", "scouting", "mapping", "lidar", "survey"})


def _finite(val: Any) -> bool:
    return isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(val)


def _valid_lat_lon(lat: Any, lon: Any) -> bool:
    return _finite(lat) and _finite(lon) and -90.0 <= float(lat) <= 90.0 and -180.0 <= float(lon) <= 180.0


def iso_utc(epoch_s: float) -> str:
    return datetime.fromtimestamp(float(epoch_s), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dt_prop(epoch_s: float) -> dict[str, Any]:
    return {"type": "Property", "value": {"@type": "DateTime", "@value": iso_utc(epoch_s)}}


def _prop(value: Any, *, observed_at: str | None = None, unit_code: str | None = None) -> dict[str, Any]:
    node: dict[str, Any] = {"type": "Property", "value": value}
    if unit_code is not None:
        node["unitCode"] = unit_code
    if observed_at is not None:
        node["observedAt"] = observed_at
    return node


def machine_entity_id(tenant_id: str, device_uuid: str) -> str:
    return f"urn:ngsi-ld:ManufacturingMachine:{tenant_id}:{device_uuid}"


def build_machine_live_attrs(robot: RobotLive, now: float) -> dict[str, Any]:
    """Build NGSI-LD normalized attributes for ManufacturingMachine live sync."""
    attrs: dict[str, Any] = {}
    tel = robot.telemetry if isinstance(robot.telemetry, dict) else None
    if tel and robot.telemetry_at is not None:
        obs = iso_utc(robot.telemetry_at)
        lat, lon = tel.get("lat"), tel.get("lon")
        if _valid_lat_lon(lat, lon):
            attrs["location"] = {
                "type": "GeoProperty",
                "value": {"type": "Point", "coordinates": [float(lon), float(lat)]},
                "observedAt": obs,
            }
        bat = tel.get("battery_pct")
        if _finite(bat):
            clamped = max(0.0, min(100.0, float(bat)))
            attrs["batteryLevel"] = _prop(round(clamped / 100.0, 4), observed_at=obs)
        lin_x = tel.get("lin_x")
        if _finite(lin_x):
            attrs["speed"] = _prop(round(abs(float(lin_x)), 3), observed_at=obs, unit_code="MTS")
        elif _finite(tel.get("speed_kmh")):
            attrs["speed"] = _prop(round(abs(float(tel["speed_kmh"])) / 3.6, 3), observed_at=obs, unit_code="MTS")
        heading = tel.get("heading_deg")
        if _finite(heading):
            attrs["heading"] = _prop(round(float(heading) % 360.0, 1), observed_at=obs, unit_code="DD")

    if robot.mode in VALID_MODES and robot.mode_at is not None:
        attrs["status"] = _prop(robot.mode, observed_at=iso_utc(robot.mode_at))

    if robot.heartbeat_at is not None:
        online = (now - robot.heartbeat_at) <= ONLINE_WINDOW_S
        attrs["connectivityStatus"] = _prop("online" if online else "offline", observed_at=iso_utc(now))
        attrs["lastHeartbeat"] = _dt_prop(robot.heartbeat_at)

    return attrs


def build_machine_example(
    tenant_id: str,
    device_uuid: str,
    robot: RobotLive,
    now: float,
    display_name: str = "Rover-01",
) -> dict[str, Any]:
    """Full ManufacturingMachine entity (vpn twin base + live robotics attrs) for SDM validation."""
    entity: dict[str, Any] = {
        "id": machine_entity_id(tenant_id, device_uuid),
        "type": "ManufacturingMachine",
        "name": _prop(display_name),
        "serialNumber": _prop(device_uuid),
        "deviceState": _prop("CLAIMED"),
        "category": _prop("robot"),
    }
    entity.update(build_machine_live_attrs(robot, now))
    return entity


def map_operation_status(mission_status: dict[str, Any]) -> tuple[str | None, str | None]:
    """Map rover mission/status payload to strict SDM (status, result)."""
    raw_state = str(mission_status.get("service_state") or "").strip().upper()
    work_fsm = str(mission_status.get("work_fsm") or "").strip().upper()
    mission = mission_status.get("mission")
    mission_state = str(mission.get("state") or "").strip().upper() if isinstance(mission, dict) else ""

    for candidate in (raw_state, mission_state):
        if candidate in _FAILED_STATES:
            return "cancelled", "failed"
        if candidate in _ABORTED_STATES:
            return "cancelled", "aborted"
        if candidate in _FINISHED_STATES:
            return "finished", "ok"
        if candidate in _ACTIVE_STATES:
            return "ongoing", None

    if work_fsm == "ESTOP_SAFE":
        return "cancelled", "failed"
    if work_fsm in _ACTIVE_WORK_FSM:
        return "ongoing", None
    return None, None


def map_operation_type(mission_status: dict[str, Any]) -> str:
    """Map rover implement_id/labour hints to strict SDM AgriParcelOperation.operationType."""
    mission = mission_status.get("mission") if isinstance(mission_status.get("mission"), dict) else {}
    hints = " ".join(
        str(v or "").lower()
        for v in (
            mission_status.get("implement_id"),
            mission_status.get("labour"),
            mission.get("labour"),
            mission.get("operation_type"),
        )
    )
    if any(k in hints for k in _PESTICIDE_HINTS):
        return "pesticide"
    if any(k in hints for k in _FERTILISER_HINTS):
        return "fertiliser"
    if any(k in hints for k in _WATER_HINTS):
        return "water"
    if any(k in hints for k in _INSPECTION_HINTS):
        return "inspection"
    return "other"


def _extract_mission_id(mission_status: dict[str, Any]) -> str | None:
    mission = mission_status.get("mission")
    if isinstance(mission, dict):
        mid = mission.get("mission_id") or mission.get("id")
        if isinstance(mid, str) and mid.strip():
            return mid.strip()
    as_applied = mission_status.get("as_applied")
    if isinstance(as_applied, dict):
        mid = as_applied.get("mission_id")
        if isinstance(mid, str) and mid.strip():
            return mid.strip()
    return None


def _extract_urn(mission_status: dict[str, Any], *keys: str) -> str | None:
    sources = [mission_status]
    if isinstance(mission_status.get("mission"), dict):
        sources.append(mission_status["mission"])
    for src in sources:
        for key in keys:
            val = src.get(key)
            if isinstance(val, str) and _URN_RE.match(val.strip()):
                return val.strip()
    return None


def operation_entity_id(tenant_id: str, device_uuid: str, mission_status: dict[str, Any]) -> tuple[str | None, bool]:
    """Return (operation_urn, is_existing_operation).

    Returns (None, False) when neither an existing operation_id nor a valid parcel_id
    is present — we never fabricate a fake hasAgriParcel.
    """
    existing = _extract_urn(mission_status, "operation_id")
    if existing is not None:
        return existing, True
    parcel_id = _extract_urn(mission_status, "parcel_id", "hasAgriParcel")
    if parcel_id is None:
        return None, False
    raw_mid = _extract_mission_id(mission_status) or "run"
    slug = _SLUG_RE.sub("-", raw_mid).strip("-")[:48] or "run"
    return f"urn:ngsi-ld:AgriParcelOperation:{tenant_id}:rover-{device_uuid[:8]}-{slug}", False


def _as_applied_attrs(mission_status: dict[str, Any]) -> dict[str, Any]:
    attrs: dict[str, Any] = {}
    as_applied = mission_status.get("as_applied")
    summary_parts: list[str] = []
    mid = _extract_mission_id(mission_status)
    if mid:
        summary_parts.append(f"mission={mid}")
    impl = mission_status.get("implement_id")
    if isinstance(impl, str) and impl.strip():
        summary_parts.append(f"implement={impl.strip()}")

    if isinstance(as_applied, dict):
        area = as_applied.get("total_area_m2")
        if _finite(area) and float(area) >= 0.0:
            attrs["surface"] = _prop(round(float(area), 2), unit_code="MTK")
        mean_vra = as_applied.get("mean_vra_pct")
        if _finite(mean_vra) and float(mean_vra) >= 0.0:
            attrs["dosisAplicada"] = _prop(round(float(mean_vra), 2), unit_code="P1")
        dist = as_applied.get("total_distance_m")
        if _finite(dist) and float(dist) >= 0.0:
            summary_parts.append(f"distance_m={round(float(dist), 1)}")
        secs = as_applied.get("active_seconds")
        if _finite(secs) and float(secs) >= 0.0:
            summary_parts.append(f"active_s={round(float(secs), 1)}")
        zones = as_applied.get("zones")
        if isinstance(zones, dict) and zones:
            summary_parts.append(f"zones={len(zones)}")

    last_err = mission_status.get("last_error")
    if isinstance(last_err, str) and last_err.strip():
        summary_parts.append(f"error={last_err.strip()[:120]}")
    if summary_parts:
        attrs["notes"] = _prop("; ".join(summary_parts))
    return attrs


def build_operation_attrs(
    tenant_id: str,
    device_uuid: str,
    mission_status: dict[str, Any],
    now: float,
    *,
    started_at: float | None = None,
) -> dict[str, Any] | None:
    """Build NGSI-LD attribute fragment to update an existing AgriParcelOperation."""
    op_status, op_result = map_operation_status(mission_status)
    if op_status is None:
        return None
    attrs: dict[str, Any] = {
        "status": _prop(op_status),
        "usesTractor": {"type": "Relationship", "object": machine_entity_id(tenant_id, device_uuid)},
        "dataProvider": _prop(DATA_PROVIDER),
    }
    implement_urn = _extract_urn(mission_status, "implement_urn", "usesImplement")
    if implement_urn is not None:
        attrs["usesImplement"] = {"type": "Relationship", "object": implement_urn}
    if started_at is not None:
        attrs["startedAt"] = _dt_prop(started_at)
    if op_status in ("finished", "cancelled"):
        attrs["endedAt"] = _dt_prop(now)
        if op_result is not None:
            attrs["result"] = _prop(op_result)
    attrs.update(_as_applied_attrs(mission_status))
    return attrs


def build_operation_entity(
    tenant_id: str,
    device_uuid: str,
    mission_status: dict[str, Any],
    now: float,
    *,
    started_at: float | None = None,
) -> dict[str, Any] | None:
    """Build a complete SDM-conformant AgriParcelOperation entity when parcel_id is present."""
    op_id, is_existing = operation_entity_id(tenant_id, device_uuid, mission_status)
    parcel_id = _extract_urn(mission_status, "parcel_id", "hasAgriParcel")
    if op_id is None or is_existing or parcel_id is None:
        return None
    start_ts = started_at if started_at is not None else now
    attrs = build_operation_attrs(tenant_id, device_uuid, mission_status, now, started_at=start_ts)
    if attrs is None:
        return None
    end_plan_ts = now if attrs["status"]["value"] in ("finished", "cancelled") else start_ts + 3600.0
    if end_plan_ts < start_ts:
        end_plan_ts = start_ts
    entity: dict[str, Any] = {
        "id": op_id,
        "type": "AgriParcelOperation",
        "hasAgriParcel": {"type": "Relationship", "object": parcel_id},
        "operationType": _prop(map_operation_type(mission_status)),
        "plannedStartAt": _dt_prop(start_ts),
        "plannedEndAt": _dt_prop(end_plan_ts),
    }
    entity.update(attrs)
    return entity
