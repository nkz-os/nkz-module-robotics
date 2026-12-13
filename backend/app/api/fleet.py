"""
Fleet routes (behind the api-gateway, signed tenant headers).

View and E-Stop: every role with access to the module — a safety stop is never
restricted. Enroll / rotate / unenroll: TenantAdmin, PlatformAdmin.
"""

import asyncio
import logging
from typing import Any, Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field

from app.db.repo import EnrollmentRepo
from app.deps import Services, get_services
from app.middleware import AuthContext, require_roles
from app.services import enrollment
from app.services.mission_dispatch import (
    IMPLEMENTS,
    LABOURS,
    POLICIES,
    MissionBuildError,
    _orion_attr,
    extract_parcel_id,
    translate_operation_to_bundle,
)
from app.services.zenoh_link import LinkDown

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/fleet", tags=["fleet"])

_viewer = require_roles("Farmer", "TechnicalConsultant", "TenantAdmin", "PlatformAdmin")
_operator = require_roles("Farmer", "TenantAdmin", "PlatformAdmin")
_admin = require_roles("TenantAdmin", "PlatformAdmin")


class ZenohCredential(BaseModel):
    endpoint: str
    username: str
    password: str
    key_prefix: str


class EnrollOut(BaseModel):
    device_uuid: str
    state: str
    zenoh: ZenohCredential
    issuer_keys: dict[str, str] | None = None


class IssuerKeysOut(BaseModel):
    keys: dict[str, str]


class OverrideIn(BaseModel):
    reason: str = Field(min_length=1, max_length=240)


class ConditionsIn(BaseModel):
    tempero: Literal["OK", "NOT_OK"]
    weather: Literal["CLEAR", "CLOUDY", "WINDY", "RAIN", "FOG", "SNOW"]
    vegetation: Literal["SHORT", "MEDIUM", "TALL"]
    source: Literal["operator_confirmed"]


class MissionDispatchIn(BaseModel):
    operation_id: str = Field(min_length=1)
    labour: str | None = None
    implement: str = "none"
    on_authority_loss: str = "stop_and_hold"
    max_speed: float = Field(default=1.0, gt=0.0, le=2.0)
    window_seconds: float = Field(default=3600.0, ge=60.0, le=8 * 3600.0)
    requires_local_engage: bool = True
    overrides: dict[str, OverrideIn] | None = None
    conditions: ConditionsIn


class MissionDispatchOut(BaseModel):
    grant_id: str
    mission_id: str
    operation_id: str
    waypoint_count: int
    keepout_count: int
    published: bool
    robot_connected: bool
    sent_at: float


class MissionCancelIn(BaseModel):
    grant_id: str | None = None
    grant_hash: str | None = None


class MissionCancelOut(BaseModel):
    published: bool
    robot_connected: bool
    sent_at: float


class PlannedOperationSummary(BaseModel):
    id: str
    operation_type: str | None = None
    status: str | None = None
    parcel_id: str | None = None
    planned_start: str | None = None
    has_route: bool = False


class PlannedOperationsOut(BaseModel):
    operations: list[PlannedOperationSummary]


class EnrollmentOut(BaseModel):
    device_uuid: str
    state: str


class EstopOut(BaseModel):
    published: bool
    robot_connected: bool
    sent_at: float


class EstopAllItem(EstopOut):
    device_uuid: str


class EstopAllOut(BaseModel):
    results: list[EstopAllItem]
    failed: list[str]


def _credential(svc: Services, tenant_id: str, issued: enrollment.IssuedCredential) -> EnrollOut:
    if not svc.settings.zenoh_robot_endpoint:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "Robot endpoint not configured")
    issuer_keys = svc.signer.public_keys_map if svc.signer is not None else None
    return EnrollOut(
        device_uuid=issued.device_uuid,
        state="applying",
        zenoh=ZenohCredential(
            endpoint=svc.settings.zenoh_robot_endpoint,
            username=issued.device_uuid,
            password=issued.password,
            key_prefix=f"nkz/{tenant_id}/{issued.device_uuid}",
        ),
        issuer_keys=issuer_keys,
    )


async def _enrolled(svc: Services, tenant_id: str, device_uuid: str):
    async with svc.db.tenant_tx(tenant_id) as conn:
        row = await EnrollmentRepo(conn).get(device_uuid)
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Robot not enrolled")
    state = getattr(getattr(svc, "link", None), "state", None)
    if state is not None:
        state.mark_enrolled(tenant_id, device_uuid)
    return row


async def _ensure_enrolled_for_safety(svc: Services, tenant_id: str, device_uuid: str) -> None:
    """Authorize E-Stop / Cancel from in-memory LiveState first so a PostgreSQL outage
    never blocks safety stops while preserving strict per-tenant isolation (R3)."""
    state = getattr(getattr(svc, "link", None), "state", None)
    if state is not None and state.is_enrolled(tenant_id, device_uuid):
        return
    try:
        await _enrolled(svc, tenant_id, device_uuid)
    except HTTPException:
        raise
    except Exception:
        logger.error("Enrollment DB check failed during safety stop", exc_info=True)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Database unavailable; use the local E-Stop",
        ) from None


@router.get("/robots")
async def list_robots(auth: AuthContext = Depends(_viewer), svc: Services = Depends(get_services)):
    orion = svc.orion(auth.tenant_id)
    try:
        twins = await orion.query_entities(type="ManufacturingMachine", q='category=="robot"', limit=1000)
    finally:
        await orion.close()
    async with svc.db.tenant_tx(auth.tenant_id) as conn:
        enrolled = {e.device_uuid: e for e in await EnrollmentRepo(conn).list_tenant()}
    robots = []
    for twin in twins:
        uuid = twin.get("id", "").rsplit(":", 1)[-1]
        live = svc.link.state.get(auth.tenant_id, uuid)
        row = enrolled.get(uuid)
        robots.append({
            "device_uuid": uuid,
            "name": (twin.get("name") or {}).get("value") or uuid,
            "enrollment": {"state": row.state} if row else None,
            "live": svc.link.state.snapshot(live) if live else None,
        })
    return {"robots": robots, "link_up": svc.link.connected}


@router.post("/robots/{device_uuid}/enroll", response_model=EnrollOut, status_code=status.HTTP_202_ACCEPTED)
async def enroll_robot(device_uuid: UUID, auth: AuthContext = Depends(_admin), svc: Services = Depends(get_services)):
    issued = await enrollment.enroll(svc, tenant_id=auth.tenant_id, device_uuid=str(device_uuid), actor=auth.user_id)
    return _credential(svc, auth.tenant_id, issued)


@router.get("/robots/{device_uuid}/enrollment", response_model=EnrollmentOut)
async def get_enrollment(device_uuid: UUID, auth: AuthContext = Depends(_viewer),
                         svc: Services = Depends(get_services)):
    row = await _enrolled(svc, auth.tenant_id, str(device_uuid))
    return EnrollmentOut(device_uuid=row.device_uuid, state=row.state)


@router.post("/robots/{device_uuid}/rotate-credential", response_model=EnrollOut,
             status_code=status.HTTP_202_ACCEPTED)
async def rotate_credential(device_uuid: UUID, auth: AuthContext = Depends(_admin),
                            svc: Services = Depends(get_services)):
    issued = await enrollment.rotate(svc, tenant_id=auth.tenant_id, device_uuid=str(device_uuid), actor=auth.user_id)
    return _credential(svc, auth.tenant_id, issued)


@router.delete("/robots/{device_uuid}/enrollment", status_code=status.HTTP_204_NO_CONTENT)
async def unenroll_robot(device_uuid: UUID, auth: AuthContext = Depends(_admin),
                         svc: Services = Depends(get_services)):
    if not await enrollment.unenroll(svc, tenant_id=auth.tenant_id, device_uuid=str(device_uuid),
                                     actor=auth.user_id, reason="operator"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Robot not enrolled")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/robots/{device_uuid}/estop", response_model=EstopOut)
async def estop_robot(device_uuid: UUID, auth: AuthContext = Depends(_viewer), svc: Services = Depends(get_services)):
    await _ensure_enrolled_for_safety(svc, auth.tenant_id, str(device_uuid))
    try:
        result = await svc.link.estop(auth.tenant_id, str(device_uuid))
    except LinkDown:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Robot link is down; use the local E-Stop") from None
    logger.warning("E-Stop requested", extra={"device_uuid": str(device_uuid), "tenant_id": auth.tenant_id,
                                              "actor": auth.user_id})
    return EstopOut(published=result.published, robot_connected=result.robot_connected, sent_at=result.sent_at)


@router.post("/actions/estop-all", response_model=EstopAllOut)
async def estop_all(auth: AuthContext = Depends(_viewer), svc: Services = Depends(get_services)):
    state = getattr(getattr(svc, "link", None), "state", None)
    robot_ids = state.tenant_robot_ids(auth.tenant_id) if state is not None else []
    if not robot_ids:
        try:
            async with svc.db.tenant_tx(auth.tenant_id) as conn:
                rows = await EnrollmentRepo(conn).list_tenant()
            robot_ids = [row.device_uuid for row in rows]
        except Exception:
            logger.error("Enrollment DB query failed during estop-all", exc_info=True)
            raise HTTPException(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Database unavailable; use the local E-Stop",
            ) from None
    # all robots at once: one unreachable robot must not delay the stop of the others
    outcomes = await asyncio.gather(*(svc.link.estop(auth.tenant_id, uid) for uid in robot_ids),
                                    return_exceptions=True)
    results, failed = [], []
    for uid, r in zip(robot_ids, outcomes, strict=True):
        if isinstance(r, LinkDown):
            failed.append(uid)  # never folded into an "ok": the operator must see it
        elif isinstance(r, BaseException):
            raise r
        else:
            results.append(EstopAllItem(device_uuid=uid, published=r.published,
                                        robot_connected=r.robot_connected, sent_at=r.sent_at))
    logger.warning("E-Stop all requested", extra={"tenant_id": auth.tenant_id, "actor": auth.user_id,
                                                  "sent": len(results), "failed": len(failed)})
    if robot_ids and not results:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Robot link is down; use the local E-Stop")
    return EstopAllOut(results=results, failed=failed)


@router.get("/issuer-keys", response_model=IssuerKeysOut)
async def get_issuer_keys(auth: AuthContext = Depends(_viewer), svc: Services = Depends(get_services)):
    """Return the platform's Ed25519 mission-issuer public key(s) for robot onboarding."""
    return IssuerKeysOut(keys=svc.signer.public_keys_map if svc.signer is not None else {})


@router.get("/operations", response_model=PlannedOperationsOut)
async def list_planned_operations(
    limit: int = Query(default=50, ge=1, le=200),
    auth: AuthContext = Depends(_viewer),
    svc: Services = Depends(get_services),
):
    """List tenant AgriParcelOperation plans from Orion-LD (created by GIS Routing)."""
    orion = svc.orion(auth.tenant_id)
    try:
        entities = await orion.query_entities(type="AgriParcelOperation", limit=limit)
    except httpx.HTTPError:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Context broker unavailable") from None
    finally:
        await orion.close()
    items: list[PlannedOperationSummary] = []
    for e in entities:
        op_id = str(e.get("id") or "")
        if not op_id:
            continue
        swaths = _orion_attr(e, "swaths")
        loc = _orion_attr(e, "location")
        access_path = _orion_attr(e, "accessPath")
        has_route = bool(
            (isinstance(swaths, dict) and swaths.get("features"))
            or (isinstance(loc, dict) and loc.get("type") in ("LineString", "MultiLineString"))
            or (isinstance(access_path, dict) and access_path.get("coordinates"))
        )
        planned = _orion_attr(e, "plannedStartAt")
        if isinstance(planned, dict):
            planned = planned.get("@value")
        items.append(
            PlannedOperationSummary(
                id=op_id,
                operation_type=_orion_attr(e, "operationType"),
                status=_orion_attr(e, "status"),
                parcel_id=extract_parcel_id(e),
                planned_start=str(planned) if planned else None,
                has_route=has_route,
            )
        )
    return PlannedOperationsOut(operations=items)


@router.post("/robots/{device_uuid}/missions", response_model=MissionDispatchOut, status_code=status.HTTP_202_ACCEPTED)
async def dispatch_robot_mission(
    device_uuid: UUID,
    body: MissionDispatchIn,
    auth: AuthContext = Depends(_operator),
    svc: Services = Depends(get_services),
):
    """Translate an Orion-LD AgriParcelOperation into a signed Plan 2 bundle and send over Zenoh."""
    await _enrolled(svc, auth.tenant_id, str(device_uuid))
    if svc.signer is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Mission issuer key not configured on platform")
    if body.labour is not None and body.labour not in LABOURS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Unsupported labour: {body.labour}")
    if body.implement not in IMPLEMENTS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Unsupported implement: {body.implement}")
    if body.on_authority_loss not in POLICIES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"Unsupported policy: {body.on_authority_loss}")
    is_admin = bool(set(auth.roles) & {"TenantAdmin", "PlatformAdmin"})
    if (not body.requires_local_engage or body.on_authority_loss == "finish_pass_then_stop") and not is_admin:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            "Remote start without local engage or finish_pass_then_stop requires TenantAdmin role",
        )

    orion = svc.orion(auth.tenant_id)
    try:
        try:
            op_entity = await orion.get_entity(body.operation_id)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                op_entity = None
            else:
                raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Context broker unavailable") from None
        except httpx.HTTPError:
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Context broker unavailable") from None
        if not op_entity or str(op_entity.get("type", "")).rsplit("/", 1)[-1] != "AgriParcelOperation":
            raise HTTPException(status.HTTP_404_NOT_FOUND, "Operation not found")

        parcel_geom: dict[str, Any] | None = None
        parcel_id = extract_parcel_id(op_entity)
        if parcel_id:
            try:
                parcel = await orion.get_entity(parcel_id)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    parcel = None
                else:
                    raise HTTPException(
                        status.HTTP_502_BAD_GATEWAY, "Parcel boundary unavailable from context broker"
                    ) from None
            except httpx.HTTPError:
                raise HTTPException(
                    status.HTTP_502_BAD_GATEWAY, "Parcel boundary unavailable from context broker"
                ) from None
            if parcel is not None:
                loc = _orion_attr(parcel, "location")
                if loc is not None:
                    parcel_geom = loc
    finally:
        await orion.close()

    overrides_map = (
        {k: {"reason": v.reason.strip()} for k, v in body.overrides.items()}
        if body.overrides
        else None
    )
    conditions_map = body.conditions.model_dump()

    try:
        bundle = translate_operation_to_bundle(
            signer=svc.signer,
            rover_id=str(device_uuid),
            operation_entity=op_entity,
            parcel_geometry=parcel_geom,
            labour=body.labour,
            implement=body.implement,
            on_authority_loss=body.on_authority_loss,
            max_speed=body.max_speed,
            window_seconds=body.window_seconds,
            requires_local_engage=body.requires_local_engage,
            overrides=overrides_map,
            conditions=conditions_map,
        )
    except MissionBuildError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from None

    # R2: persist audit + grant_id/grant_hash BEFORE publishing to Zenoh so a DB write
    # failure fails closed (mission never sent) and cancel always knows the active grant.
    try:
        async with svc.db.tenant_tx(auth.tenant_id) as conn:
            await EnrollmentRepo(conn).add_event(
                str(device_uuid),
                auth.tenant_id,
                "MISSION_DISPATCHED",
                auth.user_id,
                {
                    "operation_id": body.operation_id,
                    "grant_id": bundle.grant["id"],
                    "grant_hash": bundle.mission["grant_hash"],
                    "mission_id": bundle.mission["id"],
                    "waypoints": bundle.waypoint_count,
                    "requires_local_engage": body.requires_local_engage,
                    "conditions_source": body.conditions.source,
                    "overrides": sorted((overrides_map or {}).keys()),
                },
            )
    except Exception:
        logger.error("Audit DB write failed before mission dispatch", exc_info=True)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Audit log unavailable; mission not sent"
        ) from None

    state = getattr(getattr(svc, "link", None), "state", None)
    if state is not None:
        state.record_dispatched_grant(
            auth.tenant_id, str(device_uuid), bundle.grant["id"], bundle.mission["grant_hash"]
        )

    try:
        pub = await svc.link.dispatch_mission(
            auth.tenant_id, str(device_uuid), bundle.grant, bundle.mission, conditions=bundle.conditions
        )
    except LinkDown:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Robot link is down") from None

    return MissionDispatchOut(
        grant_id=bundle.grant["id"],
        mission_id=bundle.mission["id"],
        operation_id=body.operation_id,
        waypoint_count=bundle.waypoint_count,
        keepout_count=bundle.keepout_count,
        published=pub.published,
        robot_connected=pub.robot_connected,
        sent_at=pub.sent_at,
    )


@router.post("/robots/{device_uuid}/missions/cancel", response_model=MissionCancelOut)
async def cancel_robot_mission(
    device_uuid: UUID,
    body: MissionCancelIn | None = None,
    auth: AuthContext = Depends(_viewer),
    svc: Services = Depends(get_services),
):
    """Send a mission cancel command over Zenoh without blocking on PostgreSQL (R3 / PND-750)."""
    await _ensure_enrolled_for_safety(svc, auth.tenant_id, str(device_uuid))
    grant_id = (body.grant_id or "").strip() if body else ""
    grant_hash = (body.grant_hash or "").strip().lower() if body else ""

    state = getattr(getattr(svc, "link", None), "state", None)
    if not grant_id and not grant_hash and state is not None:
        cached = state.get_dispatched_grant(auth.tenant_id, str(device_uuid))
        if cached:
            grant_id, grant_hash = cached

    if not grant_id and not grant_hash:
        try:
            async with svc.db.tenant_tx(auth.tenant_id) as conn:
                latest = await EnrollmentRepo(conn).latest_dispatched_grant(str(device_uuid))
            if latest:
                grant_id, grant_hash = latest
        except Exception:
            logger.warning("Could not query latest dispatched grant during cancel; falling back to unsigned CANCEL")

    cancel_payload: dict[str, Any] | None = None
    if svc.signer is not None and (grant_id or grant_hash):
        cancel_payload = svc.signer.sign_cancel(
            str(device_uuid), grant_id=grant_id, grant_hash=grant_hash
        )

    try:
        pub = await svc.link.cancel_mission(auth.tenant_id, str(device_uuid), payload=cancel_payload)
    except LinkDown:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "Robot link is down; use the local E-Stop"
        ) from None

    # Best-effort audit after publish: a PostgreSQL outage must never fail a delivered cancel.
    try:
        async with svc.db.tenant_tx(auth.tenant_id) as conn:
            await EnrollmentRepo(conn).add_event(
                str(device_uuid),
                auth.tenant_id,
                "MISSION_CANCELLED",
                auth.user_id,
                {
                    "grant_id": grant_id or None,
                    "grant_hash": grant_hash or None,
                    "signed_revocation": cancel_payload is not None,
                },
            )
    except Exception:
        logger.error("Audit DB write failed after mission cancel", exc_info=True)
    return MissionCancelOut(published=pub.published, robot_connected=pub.robot_connected, sent_at=pub.sent_at)
