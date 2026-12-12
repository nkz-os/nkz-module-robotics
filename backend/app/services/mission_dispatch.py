"""Plan 2 signed mission builder: Orion-LD AgriParcelOperation -> Ed25519 grant + mission.

Pure Python (cryptography + stdlib only; no FastAPI/Zenoh/Orion I/O).
Produces grants and missions bit-for-bit compatible with Tartalo's
``grant_logic.py`` and ``mission_object.py`` (CONTRATO_ROS.md §10 / §23).
"""

from __future__ import annotations

import hashlib
import json
import math
import uuid
from dataclasses import dataclass
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

GRANT_SCHEMA_VERSION = 1
MISSION_SCHEMA_VERSION = 1

LABOURS = ("transit", "mow", "seed", "roll", "spray_row")
IMPLEMENTS = ("none", "mower", "seeder", "roller", "mister")
POLICIES = ("stop_and_hold", "disengage_stop_hold", "finish_pass_then_stop")
OVERRIDE_KEYS = ("weather", "tempero", "tall_vegetation")
VALID_TEMPERO = ("OK", "NOT_OK")
VALID_WEATHER = ("CLEAR", "CLOUDY", "WINDY", "RAIN", "FOG", "SNOW")
BAD_WEATHER = ("RAIN", "FOG", "SNOW")
VALID_VEGETATION = ("SHORT", "MEDIUM", "TALL")
VALID_CONDITION_SOURCES = ("operator_confirmed", "telemetry")

MAX_WINDOW_S = 30 * 24 * 3600.0
MAX_SPEED_MPS = 2.0
MAX_VERTICES = 64
MIN_VERTICES = 3
MAX_KEEPOUTS = 256
MIN_GEOFENCE_MARGIN_M = 8.0

_WGS84_A = 6378137.0
_WGS84_F = 1.0 / 298.257223563
_UTM_K0 = 0.9996


class MissionBuildError(ValueError):
    """Explicit domain validation error when translating an operation."""


@dataclass(frozen=True)
class SignedMissionBundle:
    grant: dict[str, Any]
    mission: dict[str, Any]
    conditions: dict[str, Any] | None
    waypoint_count: int
    keepout_count: int


def canonical_bytes(obj: Any) -> bytes:
    """JCS-canonical JSON matching Tartalo's ``grant_logic.canonical_bytes``."""
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def wgs84_to_utm(lat_deg: float, lon_deg: float) -> tuple[float, float, int]:
    """USGS transverse Mercator WGS84 -> UTM (matches ``mission_logic.wgs84_to_utm``)."""
    e2 = _WGS84_F * (2.0 - _WGS84_F)
    ep2 = e2 / (1.0 - e2)
    zone = max(1, min(60, int((lon_deg + 180.0) // 6.0) + 1))
    lon0 = math.radians((zone - 1) * 6 - 180 + 3)

    lat = math.radians(lat_deg)
    lon = math.radians(lon_deg)
    sin_lat = math.sin(lat)
    cos_lat = math.cos(lat)

    n_v = _WGS84_A / math.sqrt(1.0 - e2 * sin_lat * sin_lat)
    t_v = math.tan(lat) ** 2
    c_v = ep2 * cos_lat * cos_lat
    a_v = cos_lat * (lon - lon0)

    m_v = _WGS84_A * (
        (1.0 - e2 / 4.0 - 3.0 * e2**2 / 64.0 - 5.0 * e2**3 / 256.0) * lat
        - (3.0 * e2 / 8.0 + 3.0 * e2**2 / 32.0 + 45.0 * e2**3 / 1024.0) * math.sin(2.0 * lat)
        + (15.0 * e2**2 / 256.0 + 45.0 * e2**3 / 1024.0) * math.sin(4.0 * lat)
        - (35.0 * e2**3 / 3072.0) * math.sin(6.0 * lat)
    )

    easting = _UTM_K0 * n_v * (
        a_v
        + (1.0 - t_v + c_v) * a_v**3 / 6.0
        + (5.0 - 18.0 * t_v + t_v**2 + 72.0 * c_v - 58.0 * ep2) * a_v**5 / 120.0
    ) + 500000.0
    northing = _UTM_K0 * (
        m_v
        + n_v
        * math.tan(lat)
        * (
            a_v**2 / 2.0
            + (5.0 - t_v + 9.0 * c_v + 4.0 * c_v**2) * a_v**4 / 24.0
            + (61.0 - 58.0 * t_v + t_v**2 + 600.0 * c_v - 330.0 * ep2) * a_v**6 / 720.0
        )
    )
    if lat_deg < 0.0:
        northing += 10000000.0
    return easting, northing, zone


class MissionSigner:
    """Ed25519 signer for Plan 2 mission grants and mission payloads."""

    def __init__(self, key_id: str, private_key_hex: str):
        key_id = key_id.strip()
        if not key_id:
            raise ValueError("issuer key_id must be non-empty")
        raw = bytes.fromhex(private_key_hex.strip())
        if len(raw) != 32:
            raise ValueError("Ed25519 private key must be 32 bytes (64 hex chars)")
        self.key_id = key_id
        self._key = Ed25519PrivateKey.from_private_bytes(raw)
        pub_bytes = self._key.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        self.public_key_hex = pub_bytes.hex()

    @property
    def public_keys_map(self) -> dict[str, str]:
        return {self.key_id: self.public_key_hex}

    def sign_grant(self, grant: dict[str, Any]) -> tuple[dict[str, Any], str]:
        unsigned = dict(grant)
        unsigned["signature"] = ""
        raw = canonical_bytes(unsigned)
        sig_hex = self._key.sign(raw).hex()
        g_hash = hashlib.sha256(raw).hexdigest()
        signed = dict(unsigned)
        signed["signature"] = sig_hex
        return signed, g_hash

    def sign_mission(self, mission: dict[str, Any]) -> dict[str, Any]:
        unsigned = dict(mission)
        unsigned["signature"] = ""
        sig_hex = self._key.sign(canonical_bytes(unsigned)).hex()
        signed = dict(unsigned)
        signed["signature"] = sig_hex
        return signed


def _orion_attr(entity: dict[str, Any], name: str) -> Any:
    """Read an NGSI-LD attribute regardless of short/prefixed/full-IRI compaction."""
    for key in (name, f"nkz:{name}", f"https://nkz-os.org/ns/{name}"):
        if key in entity:
            raw = entity[key]
            if isinstance(raw, dict):
                if "object" in raw:
                    return raw["object"]
                if "value" in raw:
                    return raw["value"]
            return raw
    for k, raw in entity.items():
        if k.rsplit("/", 1)[-1].rsplit(":", 1)[-1] == name:
            if isinstance(raw, dict):
                return raw.get("object", raw.get("value"))
            return raw
    return None


def _strip_closing_vertex(ring: list[list[float]]) -> list[list[float]]:
    if len(ring) >= 2 and abs(ring[0][0] - ring[-1][0]) < 1e-12 and abs(ring[0][1] - ring[-1][1]) < 1e-12:
        return ring[:-1]
    return list(ring)


def _convex_hull(points: list[tuple[float, float]]) -> list[list[float]]:
    pts = sorted(set(points))
    if len(pts) <= 2:
        return [[p[0], p[1]] for p in pts]

    def cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in pts:
        while len(lower) >= 2 and cross(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(pts):
        while len(upper) >= 2 and cross(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    hull = lower[:-1] + upper[:-1]
    return [[round(p[0], 3), round(p[1], 3)] for p in hull]


def _simplify_ring(pts: list[list[float]], max_vertices: int = MAX_VERTICES) -> list[list[float]]:
    pts = _strip_closing_vertex(pts)
    if len(pts) <= max_vertices:
        return [[round(p[0], 3), round(p[1], 3)] for p in pts]
    # Convex hull always encloses the original ring conservatively and is guaranteed simple.
    hull = _convex_hull([(p[0], p[1]) for p in pts])
    if len(hull) <= max_vertices:
        return hull
    step = max(1, math.ceil(len(hull) / max_vertices))
    return hull[::step][:max_vertices]


def _extract_outer_ring_wgs84(geom: dict[str, Any] | None) -> list[tuple[float, float]] | None:
    if not isinstance(geom, dict):
        return None
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if not coords:
        return None
    if gtype == "Polygon" and isinstance(coords[0], list):
        ring = coords[0]
    elif gtype == "MultiPolygon" and isinstance(coords[0], list) and isinstance(coords[0][0], list):
        ring = coords[0][0]
    else:
        return None
    out: list[tuple[float, float]] = []
    for pt in ring:
        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
            lon, lat = float(pt[0]), float(pt[1])
            if math.isfinite(lat) and math.isfinite(lon):
                out.append((lon, lat))
    return out if len(out) >= 3 else None


def _line_coords_wgs84(geom: dict[str, Any] | None) -> list[list[tuple[float, float]]]:
    if not isinstance(geom, dict):
        return []
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if not coords:
        return []
    lines: list[list[Any]] = []
    if gtype == "LineString":
        lines = [coords]
    elif gtype == "MultiLineString":
        lines = [seg for seg in coords if isinstance(seg, list)]
    result: list[list[tuple[float, float]]] = []
    for seg in lines:
        pts: list[tuple[float, float]] = []
        for pt in seg:
            if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                lon, lat = float(pt[0]), float(pt[1])
                if math.isfinite(lat) and math.isfinite(lon):
                    pts.append((lon, lat))
        if pts:
            result.append(pts)
    return result


def _collect_route_segments(
    entity: dict[str, Any],
) -> list[tuple[list[tuple[float, float]], str, float | None, str | None]]:
    """Extract ordered (wgs84_pts, phase, vra_rate_pct, zone_id) segments from AgriParcelOperation."""
    op_type = str(_orion_attr(entity, "operationType") or "").strip().lower()
    segments: list[tuple[list[tuple[float, float]], str, float | None, str | None]] = []

    if op_type == "transit":
        loc = _orion_attr(entity, "location")
        for seg in _line_coords_wgs84(loc):
            segments.append((seg, "TRANSIT", None, None))
        return segments

    for seg in _line_coords_wgs84(_orion_attr(entity, "accessPath")):
        segments.append((seg, "TRANSIT", None, None))

    swaths_fc = _orion_attr(entity, "swaths")
    swath_feats = (swaths_fc or {}).get("features") if isinstance(swaths_fc, dict) else []
    for feat in swath_feats or []:
        if not isinstance(feat, dict):
            continue
        props = feat.get("properties") or {}
        kind = str(props.get("kind") or "work").strip().lower()
        phase = "HEADLAND_TURN" if ("turn" in kind or "headland" in kind) else "WORK"
        rate_raw = props.get("vra_rate_pct", props.get("rate"))
        vra_pct: float | None = None
        if isinstance(rate_raw, (int, float)) and not isinstance(rate_raw, bool) and math.isfinite(rate_raw):
            vra_pct = max(0.0, min(100.0, float(rate_raw)))
        zone_id = str(props["zone_id"]) if props.get("zone_id") else None
        for seg in _line_coords_wgs84(feat.get("geometry")):
            segments.append((seg, phase, vra_pct, zone_id))

    for seg in _line_coords_wgs84(_orion_attr(entity, "returnPath")):
        segments.append((seg, "TRANSIT", None, None))

    # Fallback: if an operation stores a bare LineString/MultiLineString in location
    if not segments:
        for seg in _line_coords_wgs84(_orion_attr(entity, "location")):
            segments.append((seg, "WORK", None, None))
    return segments


def _infer_labour(op_type: str | None) -> str:
    val = (op_type or "").strip().lower()
    if val in LABOURS:
        return val
    if "spray" in val or "phytosanitary" in val or "treatment" in val:
        return "spray_row"
    if "mow" in val or "cut" in val or "shred" in val:
        return "mow"
    if "seed" in val or "sow" in val or "plant" in val:
        return "seed"
    if "roll" in val:
        return "roll"
    return "transit"


def translate_operation_to_bundle(
    *,
    signer: MissionSigner,
    rover_id: str,
    operation_entity: dict[str, Any],
    parcel_geometry: dict[str, Any] | None = None,
    labour: str | None = None,
    implement: str = "none",
    on_authority_loss: str = "stop_and_hold",
    max_speed: float = 1.0,
    window_seconds: float = 3600.0,
    requires_local_engage: bool = True,
    overrides: dict[str, dict[str, str]] | None = None,
    conditions: dict[str, Any] | None = None,
    now_s: float | None = None,
    grant_id: str | None = None,
    mission_id: str | None = None,
) -> SignedMissionBundle:
    """Translate an Orion-LD AgriParcelOperation into a signed Plan 2 grant + mission."""
    import time

    now = float(now_s if now_s is not None else time.time())
    resolved_labour = (labour or _infer_labour(_orion_attr(operation_entity, "operationType"))).strip()
    if resolved_labour not in LABOURS:
        raise MissionBuildError(f"Unsupported labour {resolved_labour!r}; expected one of {LABOURS}")
    if implement not in IMPLEMENTS:
        raise MissionBuildError(f"Unsupported implement {implement!r}; expected one of {IMPLEMENTS}")
    if on_authority_loss not in POLICIES:
        raise MissionBuildError(f"Unsupported on_authority_loss {on_authority_loss!r}")
    if not (0.0 < max_speed <= MAX_SPEED_MPS):
        raise MissionBuildError(f"max_speed must be in (0, {MAX_SPEED_MPS}]")
    if not (60.0 <= window_seconds <= MAX_WINDOW_S):
        raise MissionBuildError(f"window_seconds must be in [60, {MAX_WINDOW_S}]")

    if overrides:
        for k, v in overrides.items():
            if k not in OVERRIDE_KEYS:
                raise MissionBuildError(f"Unsupported override key: {k!r}")
            if not isinstance(v, dict) or not str(v.get("reason") or "").strip():
                raise MissionBuildError(f"Override {k!r} requires a non-empty reason")

    if not isinstance(conditions, dict):
        raise MissionBuildError("Field conditions (tempero, weather, vegetation, source) are required")
    tempero = str(conditions.get("tempero") or "").strip()
    weather = str(conditions.get("weather") or "").strip()
    vegetation = str(conditions.get("vegetation") or "").strip()
    cond_source = str(conditions.get("source") or "").strip()
    if tempero not in VALID_TEMPERO:
        raise MissionBuildError(f"Invalid or missing tempero condition: {tempero!r}")
    if weather not in VALID_WEATHER:
        raise MissionBuildError(f"Invalid or missing weather condition: {weather!r}")
    if vegetation not in VALID_VEGETATION:
        raise MissionBuildError(f"Invalid or missing vegetation condition: {vegetation!r}")
    if cond_source not in VALID_CONDITION_SOURCES:
        raise MissionBuildError(f"Invalid or missing conditions source: {cond_source!r}")

    ov = overrides or {}
    if tempero != "OK" and "tempero" not in ov:
        raise MissionBuildError("Soil tempero is NOT_OK; explicit tempero override with reason is required")
    if weather in BAD_WEATHER and "weather" not in ov:
        raise MissionBuildError(f"Weather is {weather}; explicit weather override with reason is required")
    if vegetation == "TALL" and "tall_vegetation" not in ov:
        raise MissionBuildError("Vegetation is TALL; explicit tall_vegetation override with reason is required")

    segments = _collect_route_segments(operation_entity)
    if not segments:
        raise MissionBuildError("Operation has no route geometry (swaths/accessPath/location)")

    parcel_ring = _extract_outer_ring_wgs84(parcel_geometry)
    all_wgs84 = [pt for seg, _, _, _ in segments for pt in seg]
    if parcel_ring:
        origin_lon = sum(p[0] for p in parcel_ring) / len(parcel_ring)
        origin_lat = sum(p[1] for p in parcel_ring) / len(parcel_ring)
    else:
        origin_lon = sum(p[0] for p in all_wgs84) / len(all_wgs84)
        origin_lat = sum(p[1] for p in all_wgs84) / len(all_wgs84)

    e0, n0, utm_zone = wgs84_to_utm(origin_lat, origin_lon)

    def proj(lon: float, lat: float) -> tuple[float, float]:
        e, n, z = wgs84_to_utm(lat, lon)
        if z != utm_zone:
            raise MissionBuildError("Operation crosses UTM zone boundary")
        return round(e - e0, 3), round(n - n0, 3)

    # Project route segments into ordered metric waypoints with headings & phases.
    waypoints: list[dict[str, Any]] = []
    for seg_pts, phase, vra_pct, zone_id in segments:
        metric_pts = [proj(lon, lat) for lon, lat in seg_pts]
        for idx, (x, y) in enumerate(metric_pts):
            if idx + 1 < len(metric_pts):
                nx, ny = metric_pts[idx + 1]
                yaw = math.atan2(ny - y, nx - x)
            elif idx > 0:
                px, py = metric_pts[idx - 1]
                yaw = math.atan2(y - py, x - px)
            else:
                yaw = 0.0
            wp: dict[str, Any] = {
                "x": x,
                "y": y,
                "yaw": round(yaw, 4),
                "phase": phase,
            }
            if vra_pct is not None and phase == "WORK":
                wp["vra_rate_pct"] = round(vra_pct, 2)
            if zone_id:
                wp["zone_id"] = zone_id
            # Deduplicate zero-length consecutive points with identical phase.
            if (
                waypoints
                and abs(waypoints[-1]["x"] - x) < 0.05
                and abs(waypoints[-1]["y"] - y) < 0.05
                and waypoints[-1]["phase"] == phase
            ):
                continue
            waypoints.append(wp)

    if not waypoints:
        raise MissionBuildError("Operation yielded zero valid waypoints")

    # Project parcel geofence (or padded bounding box around route for transit operations).
    if parcel_ring:
        geofence = _simplify_ring([[proj(lon, lat)[0], proj(lon, lat)[1]] for lon, lat in parcel_ring])
    else:
        xs = [w["x"] for w in waypoints]
        ys = [w["y"] for w in waypoints]
        min_x, max_x = min(xs) - MIN_GEOFENCE_MARGIN_M, max(xs) + MIN_GEOFENCE_MARGIN_M
        min_y, max_y = min(ys) - MIN_GEOFENCE_MARGIN_M, max(ys) + MIN_GEOFENCE_MARGIN_M
        geofence = [
            [round(min_x, 3), round(min_y, 3)],
            [round(max_x, 3), round(min_y, 3)],
            [round(max_x, 3), round(max_y, 3)],
            [round(min_x, 3), round(max_y, 3)],
        ]

    if len(geofence) < MIN_VERTICES:
        raise MissionBuildError("Parcel geofence has fewer than 3 vertices")

    not_before = math.floor(now) - 5
    not_after = math.floor(now + window_seconds)

    # Project exclusionZones into dated keepouts.
    keepouts: list[dict[str, Any]] = []
    zones_fc = _orion_attr(operation_entity, "exclusionZones")
    if isinstance(zones_fc, dict):
        for idx, feat in enumerate((zones_fc.get("features") or [])[:MAX_KEEPOUTS]):
            if not isinstance(feat, dict):
                continue
            ring = _extract_outer_ring_wgs84(feat.get("geometry"))
            if not ring:
                continue
            props = feat.get("properties") or {}
            poly = _simplify_ring([[proj(lon, lat)[0], proj(lon, lat)[1]] for lon, lat in ring])
            if len(poly) < MIN_VERTICES:
                continue
            keepouts.append(
                {
                    "id": str(props.get("id") or props.get("name") or f"exclusion-{idx + 1}"),
                    "polygon": poly,
                    "not_before": not_before,
                    "not_after": not_after,
                    "reason": str(props.get("reason") or props.get("type") or "gis_exclusion"),
                }
            )

    op_id = str(operation_entity.get("id") or "")
    parcel_id = _orion_attr(operation_entity, "hasAgriParcel")
    g_id = grant_id or f"grant-{uuid.uuid4().hex[:12]}"
    m_id = mission_id or f"mission-{uuid.uuid4().hex[:12]}"

    grant_unsigned: dict[str, Any] = {
        "v": GRANT_SCHEMA_VERSION,
        "id": g_id,
        "rover_id": rover_id,
        "parcel_id": str(parcel_id or op_id),
        "geofence": geofence,
        "keepouts": keepouts,
        "not_before": not_before,
        "not_after": not_after,
        "issuer_key_id": signer.key_id,
        "requires_local_engage": bool(requires_local_engage),
        "map_ref": {
            "map_id": f"utm-{utm_zone}n",
            "frame": "utm_local",
            "origin_wgs84": {"lat": round(origin_lat, 7), "lon": round(origin_lon, 7)},
            "utm_zone": utm_zone,
        },
        "signature": "",
    }
    signed_grant, g_hash = signer.sign_grant(grant_unsigned)

    mission_unsigned: dict[str, Any] = {
        "v": MISSION_SCHEMA_VERSION,
        "id": m_id,
        "rover_id": rover_id,
        "grant_hash": g_hash,
        "intent": {
            "labour": resolved_labour,
            "implement": implement,
            "target": {"waypoints": waypoints},
        },
        "on_authority_loss": on_authority_loss,
        "constraints": {"max_speed": round(float(max_speed), 3)},
        "signature": "",
    }
    if op_id:
        mission_unsigned["operation_id"] = op_id
    if isinstance(parcel_id, str) and parcel_id.strip():
        mission_unsigned["parcel_id"] = parcel_id.strip()
    if overrides:
        mission_unsigned["overrides"] = overrides

    signed_mission = signer.sign_mission(mission_unsigned)

    cond_payload: dict[str, Any] = {
        "tempero": tempero,
        "weather": weather,
        "vegetation": vegetation,
        "source": cond_source,
        "as_of": float(conditions.get("as_of", now)),
    }

    return SignedMissionBundle(
        grant=signed_grant,
        mission=signed_mission,
        conditions=cond_payload,
        waypoint_count=len(waypoints),
        keepout_count=len(keepouts),
    )
