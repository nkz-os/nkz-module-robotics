"""
The backend's Zenoh session (user robotics-api): live robot state in, E-Stop out.

Robots publish nkz/{tenant}/{uuid}/telemetry | heartbeat | mode | mission/status
(robot spec, "Fase 4" + Hito I1/I2); the platform keeps the last value per robot
in memory (one backend replica) and fans it out to the stream listeners of that
tenant and robot. The only command sent to a robot is the E-Stop: {"data": true}
on .../safety/estop (the robot accepts nothing else and the platform can never
clear an E-Stop).

Zenoh callbacks run on Zenoh threads; they hand samples to the event loop with
call_soon_threadsafe. Blocking session calls run in a thread.
"""

import asyncio
import contextlib
import json
import logging
import re
import time
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_TENANT = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
VALID_MODES = ("MANUAL", "AUTO", "MISSION", "RECOVERY", "ESTOP")
STATE_CHANNELS = ("telemetry", "heartbeat", "mode", "mission/status")
ONLINE_WINDOW_S = 5.0  # robots send a heartbeat every second
ESTOP_PAYLOAD = json.dumps({"data": True})
CANCEL_PAYLOAD = json.dumps({"action": "CANCEL"})


class LinkDown(Exception):
    pass


@dataclass
class RobotLive:
    tenant_id: str
    device_uuid: str
    telemetry: dict[str, Any] | None = None
    telemetry_at: float | None = None
    heartbeat_at: float | None = None
    vitals_age_ms: int | None = None
    mode: str | None = None
    mode_at: float | None = None
    mission_status: dict[str, Any] | None = None
    mission_status_at: float | None = None
    updated_at: float = 0.0


@dataclass(frozen=True)
class EstopResult:
    published: bool
    robot_connected: bool
    sent_at: float  # server clock; the robot's ESTOP counts as confirmation only if reported after this


@dataclass(frozen=True)
class MissionPublishResult:
    published: bool
    robot_connected: bool
    sent_at: float


@dataclass
class LiveState:
    robots: dict[tuple[str, str], RobotLive] = field(default_factory=dict)
    _listeners: dict[tuple[str, str], set[asyncio.Queue]] = field(default_factory=lambda: defaultdict(set))
    enrolled_by_tenant: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    last_dispatched_grant: dict[tuple[str, str], tuple[str, str]] = field(default_factory=dict)
    link_up: bool = False

    def sync_enrollments(self, pairs: Iterable[tuple[str, str]]) -> None:
        fresh: dict[str, set[str]] = defaultdict(set)
        for tenant_id, device_uuid in pairs:
            fresh[tenant_id].add(device_uuid)
        self.enrolled_by_tenant = fresh

    def mark_enrolled(self, tenant_id: str, device_uuid: str) -> None:
        self.enrolled_by_tenant[tenant_id].add(device_uuid)

    def mark_unenrolled(self, tenant_id: str, device_uuid: str) -> None:
        bucket = self.enrolled_by_tenant.get(tenant_id)
        if bucket is not None:
            bucket.discard(device_uuid)
        self.last_dispatched_grant.pop((tenant_id, device_uuid), None)

    def is_enrolled(self, tenant_id: str, device_uuid: str) -> bool:
        return (
            device_uuid in self.enrolled_by_tenant.get(tenant_id, ())
            or (tenant_id, device_uuid) in self.robots
        )

    def tenant_robot_ids(self, tenant_id: str) -> list[str]:
        ids = set(self.enrolled_by_tenant.get(tenant_id, ()))
        for t, u in self.robots:
            if t == tenant_id:
                ids.add(u)
        return sorted(ids)

    def record_dispatched_grant(
        self, tenant_id: str, device_uuid: str, grant_id: str, grant_hash: str
    ) -> None:
        gid = grant_id.strip()
        ghash = grant_hash.strip().lower()
        if gid or ghash:
            self.last_dispatched_grant[(tenant_id, device_uuid)] = (gid, ghash)

    def get_dispatched_grant(self, tenant_id: str, device_uuid: str) -> tuple[str, str] | None:
        return self.last_dispatched_grant.get((tenant_id, device_uuid))

    def apply(self, key: str, payload: bytes | str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        parts = key.split("/")
        if len(parts) < 4 or parts[0] != "nkz" or not _TENANT.match(parts[1]) or not _UUID.match(parts[2]):
            return
        tenant, uuid, channel = parts[1], parts[2], "/".join(parts[3:])
        if channel not in STATE_CHANNELS:
            return
        try:
            data = json.loads(payload)
        except (TypeError, ValueError):
            return
        if not isinstance(data, dict):
            return
        robot = self.robots.setdefault((tenant, uuid), RobotLive(tenant, uuid))
        if channel == "telemetry":
            robot.telemetry, robot.telemetry_at = data, now
        elif channel == "heartbeat":
            robot.heartbeat_at = now
            age = data.get("vitals_age_ms")
            robot.vitals_age_ms = age if isinstance(age, int) else None
        elif channel == "mission/status":
            robot.mission_status, robot.mission_status_at = data, now
        elif data.get("value") in VALID_MODES:
            robot.mode, robot.mode_at = data["value"], now
        else:
            return
        robot.updated_at = now
        self._notify(robot, now)

    def get(self, tenant_id: str, device_uuid: str) -> RobotLive | None:
        return self.robots.get((tenant_id, device_uuid))

    def snapshot(self, robot: RobotLive, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        age = round(now - robot.heartbeat_at, 1) if robot.heartbeat_at is not None else None
        return {"online": age is not None and age <= ONLINE_WINDOW_S, "heartbeat_age_s": age,
                "vitals_age_ms": robot.vitals_age_ms, "mode": robot.mode, "mode_at": robot.mode_at,
                "telemetry": robot.telemetry, "mission_status": robot.mission_status,
                "mission_status_at": robot.mission_status_at}

    def subscribe(self, tenant_id: str, device_uuid: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=100)
        self._listeners[(tenant_id, device_uuid)].add(q)
        return q

    def unsubscribe(self, tenant_id: str, device_uuid: str, q: asyncio.Queue) -> None:
        self._listeners[(tenant_id, device_uuid)].discard(q)

    def _notify(self, robot: RobotLive, now: float) -> None:
        event = {"type": "state", **self.snapshot(robot, now)}
        for q in list(self._listeners.get((robot.tenant_id, robot.device_uuid), ())):
            if q.full():
                q.get_nowait()  # slow listener: drop the oldest, keep the newest
            q.put_nowait(event)

    def set_link(self, up: bool) -> None:
        if up == self.link_up:
            return
        self.link_up = up
        for queues in self._listeners.values():
            for q in list(queues):
                if not q.full():
                    q.put_nowait({"type": "link", "state": "up" if up else "down"})


class ZenohLink:
    def __init__(self, endpoint: str, user: str, password: str, state: LiveState, session_factory=None,
                 poll_interval: float = 2.0):
        self._endpoint, self._user, self._password = endpoint, user, password
        self.state = state
        self._factory = session_factory or self._open_real
        self._poll = poll_interval
        self._session = None
        self._publishers: dict[str, Any] = {}
        self._task: asyncio.Task | None = None
        self.connected = False

    def _open_real(self):
        import zenoh

        cfg = zenoh.Config()
        cfg.insert_json5("mode", '"client"')
        cfg.insert_json5("connect/endpoints", json.dumps([self._endpoint]))
        cfg.insert_json5("scouting/multicast/enabled", "false")
        cfg.insert_json5("transport/auth/usrpwd", json.dumps({"user": self._user, "password": self._password}))
        return zenoh.open(cfg)

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="zenoh-link")

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()

        def on_sample(sample) -> None:
            payload = sample.payload.to_bytes() if hasattr(sample.payload, "to_bytes") else sample.payload
            loop.call_soon_threadsafe(self.state.apply, str(sample.key_expr), payload)

        backoff = 1.0
        while True:
            if self._session is None:
                try:
                    self._session = await asyncio.to_thread(self._factory)
                    for channel in STATE_CHANNELS:
                        await asyncio.to_thread(self._session.declare_subscriber, f"nkz/*/*/{channel}", on_sample)
                    backoff = 1.0
                except Exception as exc:  # router unreachable or credentials refused: retry with backoff
                    logger.warning("zenoh session not available: %s", type(exc).__name__)
                    self._session = None
                    self._set_connected(False)
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30.0)
                    continue
            try:
                routers = await asyncio.to_thread(lambda: list(self._session.info.routers_zid()))
            except Exception:  # a closed session raises; reopen
                routers = []
                self._session, self._publishers = None, {}
            self._set_connected(bool(routers))
            await asyncio.sleep(self._poll)

    def _set_connected(self, up: bool) -> None:
        if up != self.connected:
            logger.info("zenoh link %s", "up" if up else "down")
        self.connected = up
        self.state.set_link(up)

    async def estop(self, tenant_id: str, device_uuid: str) -> EstopResult:
        if not _TENANT.match(tenant_id) or not _UUID.match(device_uuid):
            raise ValueError("invalid robot id")
        if not self.connected or self._session is None:
            raise LinkDown("zenoh router not reachable")
        key = f"nkz/{tenant_id}/{device_uuid}/safety/estop"
        session = self._session

        def publish() -> tuple[bool, float]:
            # the poller may be up to one interval stale: ask the session now
            if not list(session.info.routers_zid()):
                raise LinkDown("zenoh router not reachable")
            pub = self._publishers.get(key)
            fresh = pub is None
            if fresh:
                import zenoh

                pub = self._publishers[key] = session.declare_publisher(
                    key, congestion_control=zenoh.CongestionControl.BLOCK, priority=zenoh.Priority.REAL_TIME,
                    express=True)
            sent_at = time.time()
            pub.put(ESTOP_PAYLOAD)  # send first; whether the robot listens is only reported
            if fresh:
                deadline = time.monotonic() + 0.5  # matching status propagates shortly after declaring
                while not pub.matching_status.matching and time.monotonic() < deadline:
                    time.sleep(0.05)
            return bool(pub.matching_status.matching), sent_at

        try:
            robot_connected, sent_at = await asyncio.to_thread(publish)
        except LinkDown:
            raise
        except Exception as exc:
            raise LinkDown(type(exc).__name__) from None
        logger.warning("E-Stop sent", extra={"tenant_id": tenant_id, "device_uuid": device_uuid,
                                             "robot_connected": robot_connected})
        return EstopResult(published=True, robot_connected=robot_connected, sent_at=sent_at)

    async def _publish_downlink(self, tenant_id: str, device_uuid: str, channel: str,
                                payload: str | bytes, *, urgent: bool = False) -> tuple[bool, float]:
        if not _TENANT.match(tenant_id) or not _UUID.match(device_uuid):
            raise ValueError("invalid robot id")
        if not self.connected or self._session is None:
            raise LinkDown("zenoh router not reachable")
        key = f"nkz/{tenant_id}/{device_uuid}/{channel}"
        session = self._session

        def publish() -> tuple[bool, float]:
            if not list(session.info.routers_zid()):
                raise LinkDown("zenoh router not reachable")
            pub = self._publishers.get(key)
            fresh = pub is None
            if fresh:
                import zenoh

                if urgent:
                    pub = self._publishers[key] = session.declare_publisher(
                        key, congestion_control=zenoh.CongestionControl.BLOCK,
                        priority=zenoh.Priority.REAL_TIME, express=True)
                else:
                    pub = self._publishers[key] = session.declare_publisher(
                        key, congestion_control=zenoh.CongestionControl.BLOCK)
            sent_at = time.time()
            pub.put(payload)
            if fresh:
                deadline = time.monotonic() + 0.5
                while not pub.matching_status.matching and time.monotonic() < deadline:
                    time.sleep(0.05)
            return bool(pub.matching_status.matching), sent_at

        try:
            return await asyncio.to_thread(publish)
        except LinkDown:
            raise
        except Exception as exc:
            raise LinkDown(type(exc).__name__) from None

    async def dispatch_mission(
        self,
        tenant_id: str,
        device_uuid: str,
        grant: dict[str, Any],
        mission: dict[str, Any],
        conditions: dict[str, Any] | None = None,
    ) -> MissionPublishResult:
        """Publish signed grant + mission (and optional ODD conditions) to the robot."""
        if conditions is not None:
            await self._publish_downlink(
                tenant_id, device_uuid, "conditions", json.dumps(conditions))
        await self._publish_downlink(
            tenant_id, device_uuid, "mission/grant", json.dumps(grant))
        robot_connected, sent_at = await self._publish_downlink(
            tenant_id, device_uuid, "mission/submit", json.dumps(mission))
        logger.info("Signed mission dispatched", extra={
            "tenant_id": tenant_id, "device_uuid": device_uuid,
            "mission_id": mission.get("id"), "robot_connected": robot_connected,
        })
        return MissionPublishResult(published=True, robot_connected=robot_connected, sent_at=sent_at)

    async def cancel_mission(
        self,
        tenant_id: str,
        device_uuid: str,
        payload: dict[str, Any] | None = None,
    ) -> MissionPublishResult:
        """Publish mission cancel (signed revocation when available, else strict CANCEL)."""
        raw = json.dumps(payload, separators=(",", ":")) if payload is not None else CANCEL_PAYLOAD
        robot_connected, sent_at = await self._publish_downlink(
            tenant_id, device_uuid, "mission/cancel", raw, urgent=True)
        logger.warning("Mission cancel sent", extra={
            "tenant_id": tenant_id, "device_uuid": device_uuid, "robot_connected": robot_connected,
            "signed_revocation": bool(payload and payload.get("signature")),
        })
        return MissionPublishResult(published=True, robot_connected=robot_connected, sent_at=sent_at)

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        if self._session is not None:
            await asyncio.to_thread(self._session.close)
            self._session = None
        self._set_connected(False)
