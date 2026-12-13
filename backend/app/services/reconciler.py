"""
Background reconciliation.

* Every robot enrolled here must still be a CLAIMED robot of the same tenant in
  vpn; a revoked, removed or moved device loses its Zenoh credential. A vpn
  outage removes nothing.
* The router config is re-applied every cycle: a no-op when the router already
  runs it, and the repair when an earlier apply (enroll, rotate, unenroll)
  failed half-way.
* The twin's live SDM attributes (location, batteryLevel, status, speed, heading,
  connectivityStatus, lastHeartbeat) follow live telemetry, throttled per robot
  to LOCATION_SYNC seconds (with fast flush on status / connectivity transitions).
* Mission execution state with a valid operation_id or parcel_id is persisted to
  AgriParcelOperation in Orion-LD using strict SDM enums.
"""

import asyncio
import logging
import time
from dataclasses import dataclass

from app.db.repo import EnrollmentRepo
from app.deps import Services
from app.services import enrollment
from app.services.sdm_twin import (
    build_machine_live_attrs,
    build_operation_attrs,
    build_operation_entity,
    machine_entity_id,
    map_operation_status,
    operation_entity_id,
)
from app.services.vpn_client import VpnUnavailable

logger = logging.getLogger(__name__)

MIN_STATE_FLUSH_S = 2.0
OPERATION_SYNC_S = 60.0


@dataclass
class _TwinSyncCursor:
    last_sync_at: float
    last_status: str | None = None
    last_connectivity: str | None = None


@dataclass
class _OpSyncCursor:
    entity_id: str
    started_at: float
    last_status: str | None = None
    last_sync_at: float = 0.0
    created: bool = False


async def reconcile_once(svc: Services) -> dict:
    async with svc.db.platform_tx() as conn:
        rows = await EnrollmentRepo(conn).list_all()
    if getattr(svc, "link", None) is not None and getattr(svc.link, "state", None) is not None:
        svc.link.state.sync_enrollments((r.tenant_id, r.device_uuid) for r in rows)
    unenrolled: list[str] = []
    for row in rows:
        try:
            device = await svc.vpn.get_device(row.device_uuid)
        except VpnUnavailable:
            logger.warning("vpn unavailable during reconcile; keeping enrollments")
            return {"unenrolled": unenrolled, "applied": None}
        if device is None or device.state != "CLAIMED" or device.tenant_id != row.tenant_id:
            reason = "vpn_missing" if device is None else f"vpn_{device.state.lower()}"
            async with svc.db.platform_tx() as conn:
                repo = EnrollmentRepo(conn)
                await repo.delete(row.device_uuid)
                await repo.add_event(row.device_uuid, row.tenant_id, "UNENROLLED", "reconciler", {"reason": reason})
            unenrolled.append(row.device_uuid)
            logger.warning("robot unenrolled by reconciler", extra={"device_uuid": row.device_uuid, "reason": reason})
    applied = await enrollment.apply_acl(svc)
    return {"unenrolled": unenrolled, "applied": applied}


async def sync_twins_once(svc: Services, last_sync: dict, now: float | None = None) -> int:
    """Sync ManufacturingMachine live SDM attributes to Orion-LD with throttling."""
    now = time.time() if now is None else now
    written = 0
    for (tenant, uuid), robot in list(svc.link.state.robots.items()):
        attrs = build_machine_live_attrs(robot, now)
        if not attrs:
            continue

        status_val = attrs["status"]["value"] if "status" in attrs else None
        conn_val = attrs["connectivityStatus"]["value"] if "connectivityStatus" in attrs else None
        prev_raw = last_sync.get((tenant, uuid))
        prev = prev_raw if isinstance(prev_raw, _TwinSyncCursor) else (
            _TwinSyncCursor(last_sync_at=float(prev_raw)) if prev_raw is not None else None
        )

        if prev is not None:
            state_changed = (status_val != prev.last_status) or (conn_val != prev.last_connectivity)
            elapsed = now - prev.last_sync_at
            if state_changed:
                if elapsed < MIN_STATE_FLUSH_S:
                    continue
            else:
                if robot.updated_at <= prev.last_sync_at or elapsed < svc.settings.location_sync_seconds:
                    continue

        orion = svc.orion(tenant)
        try:  # POST /attrs creates missing attributes and overwrites existing ones
            await orion.append_entity_attrs(machine_entity_id(tenant, uuid), attrs)
            last_sync[(tenant, uuid)] = _TwinSyncCursor(
                last_sync_at=now,
                last_status=status_val,
                last_connectivity=conn_val,
            )
            written += 1
        except Exception as exc:  # broker hiccup: retried on the next tick
            logger.warning("twin live sync failed: %s", type(exc).__name__, extra={"device_uuid": uuid})
        finally:
            await orion.close()
    return written


# Backwards-compatible alias kept for existing callers/tests.
sync_locations_once = sync_twins_once


async def sync_operations_once(svc: Services, op_state: dict, now: float | None = None) -> int:
    """Persist rover mission/status updates to AgriParcelOperation in Orion-LD."""
    now = time.time() if now is None else now
    written = 0
    for (tenant, uuid), robot in list(svc.link.state.robots.items()):
        ms = robot.mission_status
        if not isinstance(ms, dict) or robot.mission_status_at is None:
            continue
        op_id, is_existing = operation_entity_id(tenant, uuid, ms)
        if op_id is None:
            continue
        op_status, _ = map_operation_status(ms)
        if op_status is None:
            continue

        key = (tenant, uuid, op_id)
        cursor: _OpSyncCursor | None = op_state.get(key)
        if cursor is None:
            cursor = _OpSyncCursor(entity_id=op_id, started_at=now, created=is_existing)
        else:
            status_changed = op_status != cursor.last_status
            if not status_changed:
                if op_status in ("finished", "cancelled"):
                    continue  # terminal state already persisted
                if robot.mission_status_at <= cursor.last_sync_at or (now - cursor.last_sync_at) < OPERATION_SYNC_S:
                    continue

        orion = svc.orion(tenant)
        try:
            if not cursor.created:
                entity = build_operation_entity(tenant, uuid, ms, now, started_at=cursor.started_at)
                if entity is None:
                    continue
                result = await orion.upsert_entities_batch([entity])
                if isinstance(result, dict) and result.get("errors"):
                    logger.warning("operation upsert rejected %s", op_id, extra={"device_uuid": uuid})
                    continue
                cursor.created = True
            else:
                attrs = build_operation_attrs(tenant, uuid, ms, now, started_at=cursor.started_at)
                if attrs is None:
                    continue
                await orion.append_entity_attrs(op_id, attrs)
            cursor.last_status = op_status
            cursor.last_sync_at = now
            op_state[key] = cursor
            written += 1
        except Exception as exc:
            logger.warning("operation sync failed: %s", type(exc).__name__, extra={"device_uuid": uuid})
        finally:
            await orion.close()
    return written


async def _loop(name: str, fn, interval: float):
    while True:
        try:
            await fn()
        except Exception:  # keep the loop alive, but never hide the failure
            logger.exception("%s iteration failed", name)
        await asyncio.sleep(interval)


def start(svc: Services) -> list[asyncio.Task]:
    last_twin: dict = {}
    last_op: dict = {}
    return [
        asyncio.create_task(_loop("reconcile", lambda: reconcile_once(svc), svc.settings.reconcile_interval_seconds),
                            name="robotics-reconcile"),
        asyncio.create_task(_loop("twin sync", lambda: sync_twins_once(svc, last_twin), 5.0),
                            name="robotics-twin-sync"),
        asyncio.create_task(_loop("operation sync", lambda: sync_operations_once(svc, last_op), 5.0),
                            name="robotics-operation-sync"),
    ]
