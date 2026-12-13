"""Signed mission builder: Orion-LD AgriParcelOperation -> Ed25519 grant + mission.

Pure Python (cryptography + stdlib only; no FastAPI/Zenoh/Orion I/O).
Fail-closed on any exclusion geometry that cannot be represented, on any parcel
boundary exceeding the 64-vertex limit or missing for non-transit work, and on
missing/unoverridden field conditions.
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
MISSION_SCHEMA_VERSION = 2

LABOURS = ("transit", "mow", "seed", "roll", "spray_row")
IMPLEMENTS = ("none", "mower", "seeder", "roller", "mister")
POLICIES = ("stop_and_hold", "disengage_stop_hold", "finish_pass_then_stop")
OVERRIDE_KEYS = ("weather", "tempero", "tall_vegetation")
VALID_TEMPERO = ("OK", "NOT_OK")
VALID_WEATHER = ("CLEAR", "CLOUDY", "WINDY", "RAIN", "FOG", "SNOW")
BAD_WEATHER = ("RAIN", "FOG", "SNOW")
VALID_VEGETATION = ("SHORT", "MEDIUM", "TALL")
VALID_CONDITION_SOURCES = ("operator_confirmed",)
NON_DISPATCHABLE_OP_STATUSES = ("finished", "cancelled", "completed", "aborted")

MAX_WINDOW_S = 8 * 3600.0
MAX_SPEED_MPS = 2.0
MAX_VERTICES = 512
MAX_TOTAL_VERTICES = 4096
MIN_VERTICES = 3
MIN_AREA_M2 = 10.0
MAX_AREA_M2 = 10_000_000.0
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
    conditions: dict[str, Any]
    waypoint_count: int
    keepout_count: int


def canonical_bytes(obj: Any) -> bytes:
    """Deterministic compact JSON over UTF-8, rejecting NaN/Infinity."""
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def wgs84_to_utm(lat_deg: float, lon_deg: float) -> tuple[float, float, int]:
    """USGS transverse Mercator WGS84 -> UTM."""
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
    """Ed25519 signer for mission grants and mission payloads."""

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

    def sign_cancel(
        self,
        rover_id: str,
        *,
        grant_id: str = "",
        grant_hash: str = "",
        now_s: float | None = None,
    ) -> dict[str, Any]:
        """Sign an Ed25519 grant revocation cancel payload (PND-750, contract v1.35)."""
        import time

        gid = grant_id.strip()
        ghash = grant_hash.strip().lower()
        if not gid and not ghash:
            raise ValueError("sign_cancel requires grant_id or grant_hash")
        unsigned: dict[str, Any] = {
            "v": 1,
            "action": "CANCEL",
            "rover_id": rover_id,
            "issued_at": float(now_s if now_s is not None else time.time()),
            "issuer_key_id": self.key_id,
            "signature": "",
        }
        if gid:
            unsigned["grant_id"] = gid
        if ghash:
            unsigned["grant_hash"] = ghash
        sig_hex = self._key.sign(canonical_bytes(unsigned)).hex()
        signed = dict(unsigned)
        signed["signature"] = sig_hex
        return signed


def extract_parcel_id(entity: dict[str, Any]) -> str | None:
    """Read parcel relationship from either canonical hasAgriParcel or legacy refAgriParcel."""
    raw = _orion_attr(entity, "hasAgriParcel") or _orion_attr(entity, "refAgriParcel")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    return None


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


def _polygon_area(vertices: list[list[float]]) -> float:
    total = 0.0
    n = len(vertices)
    for i in range(n):
        x1, y1 = vertices[i][0], vertices[i][1]
        x2, y2 = vertices[(i + 1) % n][0], vertices[(i + 1) % n][1]
        total += x1 * y2 - x2 * y1
    return total / 2.0


def _segments_intersect(p1: list[float], p2: list[float], p3: list[float], p4: list[float]) -> bool:
    def orient(a: list[float], b: list[float], c: list[float]) -> int:
        v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        if v > 1e-12:
            return 1
        if v < -1e-12:
            return -1
        return 0

    def on_seg(a: list[float], b: list[float], p: list[float]) -> bool:
        return (
            min(a[0], b[0]) - 1e-12 <= p[0] <= max(a[0], b[0]) + 1e-12
            and min(a[1], b[1]) - 1e-12 <= p[1] <= max(a[1], b[1]) + 1e-12
        )

    d1 = orient(p3, p4, p1)
    d2 = orient(p3, p4, p2)
    d3 = orient(p1, p2, p3)
    d4 = orient(p1, p2, p4)
    if d1 != d2 and d3 != d4:
        return True
    if d1 == 0 and on_seg(p3, p4, p1):
        return True
    if d2 == 0 and on_seg(p3, p4, p2):
        return True
    if d3 == 0 and on_seg(p1, p2, p3):
        return True
    return bool(d4 == 0 and on_seg(p1, p2, p4))


def _polygon_is_simple(vertices: list[list[float]]) -> bool:
    n = len(vertices)
    eps = 1e-12
    mins_x = [0.0] * n
    maxs_x = [0.0] * n
    mins_y = [0.0] * n
    maxs_y = [0.0] * n
    for i in range(n):
        x1, y1 = vertices[i]
        x2, y2 = vertices[(i + 1) % n]
        if x1 <= x2:
            mins_x[i], maxs_x[i] = x1 - eps, x2 + eps
        else:
            mins_x[i], maxs_x[i] = x2 - eps, x1 + eps
        if y1 <= y2:
            mins_y[i], maxs_y[i] = y1 - eps, y2 + eps
        else:
            mins_y[i], maxs_y[i] = y2 - eps, y1 + eps
    for i in range(n):
        a1, a2 = vertices[i], vertices[(i + 1) % n]
        ax0, ax1, ay0, ay1 = mins_x[i], maxs_x[i], mins_y[i], maxs_y[i]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            if ax1 < mins_x[j] or maxs_x[j] < ax0 or ay1 < mins_y[j] or maxs_y[j] < ay0:
                continue
            if _segments_intersect(a1, a2, vertices[j], vertices[(j + 1) % n]):
                return False
    return True


def _strip_closing_and_dupes(ring: list[list[float]]) -> list[list[float]]:
    out: list[list[float]] = []
    for pt in ring:
        p = [round(pt[0], 3), round(pt[1], 3)]
        if out and abs(out[-1][0] - p[0]) < 1e-9 and abs(out[-1][1] - p[1]) < 1e-9:
            continue
        out.append(p)
    if len(out) >= 2 and abs(out[0][0] - out[-1][0]) < 1e-9 and abs(out[0][1] - out[-1][1]) < 1e-9:
        out.pop()
    return out


def _convex_hull(points: list[tuple[float, float]]) -> list[list[float]]:
    pts = sorted(set(points))
    if len(pts) <= 2:
        return [[round(p[0], 3), round(p[1], 3)] for p in pts]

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


def _parse_wgs84_ring(raw_ring: Any, *, context: str) -> list[tuple[float, float]]:
    if not isinstance(raw_ring, list) or len(raw_ring) < MIN_VERTICES:
        raise MissionBuildError(f"Invalid {context} ring: expected at least {MIN_VERTICES} coordinates")
    out: list[tuple[float, float]] = []
    for pt in raw_ring:
        if not isinstance(pt, (list, tuple)) or len(pt) < 2:
            raise MissionBuildError(f"Invalid coordinate in {context}")
        lon, lat = float(pt[0]), float(pt[1])
        if not (math.isfinite(lat) and math.isfinite(lon) and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
            raise MissionBuildError(f"Non-finite or out-of-range WGS84 coordinate in {context}")
        out.append((lon, lat))
    return out


def _extract_parcel_rings_wgs84(
    geom: dict[str, Any],
) -> tuple[list[tuple[float, float]], list[list[tuple[float, float]]]]:
    """Extract (outer_ring, hole_rings) from a parcel Polygon (or single-part MultiPolygon).

    Raises MissionBuildError on unsupported geometry or multi-part MultiPolygon so parts
    and holes are never silently dropped.
    """
    if not isinstance(geom, dict):
        raise MissionBuildError("Parcel boundary must be a GeoJSON Polygon")
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if gtype == "Polygon" and isinstance(coords, list) and coords:
        rings = coords
    elif gtype == "MultiPolygon" and isinstance(coords, list):
        if len(coords) != 1 or not isinstance(coords[0], list) or not coords[0]:
            raise MissionBuildError("MultiPolygon parcel with multiple parts is not supported")
        rings = coords[0]
    else:
        raise MissionBuildError(f"Unsupported parcel boundary geometry type: {gtype!r}")
    outer = _parse_wgs84_ring(rings[0], context="parcel outer boundary")
    holes = [_parse_wgs84_ring(r, context=f"parcel hole {i + 1}") for i, r in enumerate(rings[1:])]
    return outer, holes


def _extract_exclusion_rings_wgs84(geom: Any) -> list[list[tuple[float, float]]]:
    """Extract one outer ring per polygon part from a Polygon or MultiPolygon exclusion.

    Raises MissionBuildError on any non-polygonal geometry (Point, LineString, etc.) so
    exclusions are never silently dropped.
    """
    if not isinstance(geom, dict):
        raise MissionBuildError("Exclusion zone feature has missing or invalid geometry")
    gtype = geom.get("type")
    coords = geom.get("coordinates")
    if gtype == "Polygon" and isinstance(coords, list) and coords:
        return [_parse_wgs84_ring(coords[0], context="exclusion polygon")]
    if gtype == "MultiPolygon" and isinstance(coords, list) and coords:
        rings: list[list[tuple[float, float]]] = []
        for idx, part in enumerate(coords):
            if not isinstance(part, list) or not part:
                raise MissionBuildError(f"Invalid exclusion MultiPolygon part {idx + 1}")
            rings.append(_parse_wgs84_ring(part[0], context=f"exclusion MultiPolygon part {idx + 1}"))
        return rings
    raise MissionBuildError(
        f"Unsupported exclusion geometry type {gtype!r}: only Polygon and MultiPolygon can be encoded as keepouts"
    )


def _prepare_geofence_polygon(pts: list[list[float]]) -> list[list[float]]:
    """Validate outer geofence strictly WITHOUT enlarging (no convex hull fallback)."""
    poly = _strip_closing_and_dupes(pts)
    if len(poly) < MIN_VERTICES:
        raise MissionBuildError("Parcel geofence has fewer than 3 distinct vertices")
    if len(poly) > MAX_VERTICES:
        raise MissionBuildError(
            f"Parcel geofence has {len(poly)} vertices (maximum {MAX_VERTICES}); "
            "simplify inward before dispatch (outer boundary is never enlarged)"
        )
    if not _polygon_is_simple(poly):
        raise MissionBuildError("Parcel geofence is self-intersecting")
    area = abs(_polygon_area(poly))
    if not (MIN_AREA_M2 <= area <= MAX_AREA_M2):
        raise MissionBuildError(f"Parcel geofence area {area:.2f} m² is out of bounds [{MIN_AREA_M2}, {MAX_AREA_M2}]")
    return poly


def _prepare_keepout_polygon(pts: list[list[float]], *, label: str) -> list[list[float]]:
    """Validate a keepout polygon. For >64 vertices, convex hull is strictly conservative
    (it can only enlarge the forbidden zone, never shrink it)."""
    poly = _strip_closing_and_dupes(pts)
    if len(poly) > MAX_VERTICES:
        poly = _convex_hull([(p[0], p[1]) for p in poly])
    if len(poly) < MIN_VERTICES:
        raise MissionBuildError(f"Exclusion {label!r} has fewer than 3 distinct vertices")
    if len(poly) > MAX_VERTICES:
        raise MissionBuildError(f"Exclusion {label!r} exceeds {MAX_VERTICES} vertices even after convex hull")
    if not _polygon_is_simple(poly):
        # Conservative fallback: convex hull encloses the entire non-simple exclusion.
        poly = _convex_hull([(p[0], p[1]) for p in poly])
        if len(poly) < MIN_VERTICES or len(poly) > MAX_VERTICES or not _polygon_is_simple(poly):
            raise MissionBuildError(f"Exclusion {label!r} could not be converted to a simple polygon")
    if abs(_polygon_area(poly)) <= 1e-3:
        raise MissionBuildError(f"Exclusion {label!r} has zero area")
    return poly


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
    """Translate an Orion-LD AgriParcelOperation into a signed grant + mission."""
    import time

    now = float(now_s if now_s is not None else time.time())
    op_status = str(_orion_attr(operation_entity, "status") or "").strip().lower()
    if op_status in NON_DISPATCHABLE_OP_STATUSES:
        raise MissionBuildError(f"Operation status {op_status!r} cannot be dispatched")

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

    # Blocker 3 + second-pass (a): parcel polygon is required unless pure transit
    # with implement == "none" AND zero non-TRANSIT (WORK/HEADLAND_TURN) segments.
    has_non_transit_segments = any(phase != "TRANSIT" for _, phase, _, _ in segments)
    parcel_ring: list[tuple[float, float]] | None = None
    parcel_holes: list[list[tuple[float, float]]] = []
    if parcel_geometry is not None:
        parcel_ring, parcel_holes = _extract_parcel_rings_wgs84(parcel_geometry)
    elif resolved_labour != "transit" or implement != "none" or has_non_transit_segments:
        raise MissionBuildError(
            "Parcel boundary polygon is required for any mission with non-transit labour, "
            "work waypoints, or an attached implement"
        )

    all_wgs84 = [pt for seg, _, _, _ in segments for pt in seg]
    if parcel_ring is not None:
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

    # Blocker 2: validate geofence strictly (never enlarge via convex hull).
    if parcel_ring is not None:
        geofence = _prepare_geofence_polygon([[proj(lon, lat)[0], proj(lon, lat)[1]] for lon, lat in parcel_ring])
    else:
        # Transit-only bounding box around route.
        xs = [w["x"] for w in waypoints]
        ys = [w["y"] for w in waypoints]
        min_x, max_x = min(xs) - MIN_GEOFENCE_MARGIN_M, max(xs) + MIN_GEOFENCE_MARGIN_M
        min_y, max_y = min(ys) - MIN_GEOFENCE_MARGIN_M, max(ys) + MIN_GEOFENCE_MARGIN_M
        geofence = _prepare_geofence_polygon([
            [round(min_x, 3), round(min_y, 3)],
            [round(max_x, 3), round(min_y, 3)],
            [round(max_x, 3), round(max_y, 3)],
            [round(min_x, 3), round(max_y, 3)],
        ])

    not_before = math.floor(now) - 5
    not_after = math.floor(now + window_seconds)

    keepouts: list[dict[str, Any]] = []

    def _add_keepout(kid: str, ring_wgs84: list[tuple[float, float]], reason: str) -> None:
        if len(keepouts) >= MAX_KEEPOUTS:
            raise MissionBuildError(f"Operation exceeds maximum supported keepouts ({MAX_KEEPOUTS})")
        poly = _prepare_keepout_polygon([[proj(lon, lat)[0], proj(lon, lat)[1]] for lon, lat in ring_wgs84], label=kid)
        keepouts.append(
            {
                "id": kid,
                "polygon": poly,
                "not_before": not_before,
                "not_after": not_after,
                "reason": reason,
            }
        )

    # Blocker 2: parcel interior holes become explicit keepouts (never dropped).
    for h_idx, hole_ring in enumerate(parcel_holes):
        _add_keepout(f"parcel-hole-{h_idx + 1}", hole_ring, "parcel_hole")

    # Blocker 1: every exclusion part becomes a keepout; unsupported geometries raise 422.
    zones_fc = _orion_attr(operation_entity, "exclusionZones")
    if zones_fc is not None:
        if not isinstance(zones_fc, dict) or not isinstance(zones_fc.get("features"), list):
            raise MissionBuildError("Invalid exclusionZones format: expected GeoJSON FeatureCollection")
        for idx, feat in enumerate(zones_fc["features"]):
            if not isinstance(feat, dict):
                raise MissionBuildError(f"Invalid exclusion feature at index {idx}")
            props = feat.get("properties") or {}
            base_id = str(props.get("id") or props.get("name") or f"exclusion-{idx + 1}")
            reason = str(props.get("reason") or props.get("type") or "gis_exclusion")
            rings = _extract_exclusion_rings_wgs84(feat.get("geometry"))
            for part_idx, ring in enumerate(rings):
                kid = base_id if len(rings) == 1 else f"{base_id}-{part_idx + 1}"
                _add_keepout(kid, ring, reason)

    total_vertices = len(geofence) + sum(len(k["polygon"]) for k in keepouts)
    if total_vertices > MAX_TOTAL_VERTICES:
        raise MissionBuildError(
            f"Grant has {total_vertices} total polygon vertices (maximum {MAX_TOTAL_VERTICES})"
        )

    op_id = str(operation_entity.get("id") or "")
    parcel_id = extract_parcel_id(operation_entity)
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

    cond_payload: dict[str, Any] = {
        "tempero": tempero,
        "weather": weather,
        "vegetation": vegetation,
        "source": cond_source,
        "as_of": float(conditions.get("as_of", now)),
    }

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
        "conditions": cond_payload,
        "signature": "",
    }
    if op_id:
        mission_unsigned["operation_id"] = op_id
    if isinstance(parcel_id, str) and parcel_id.strip():
        mission_unsigned["parcel_id"] = parcel_id.strip()
    if overrides:
        mission_unsigned["overrides"] = overrides

    signed_mission = signer.sign_mission(mission_unsigned)

    return SignedMissionBundle(
        grant=signed_grant,
        mission=signed_mission,
        conditions=cond_payload,
        waypoint_count=len(waypoints),
        keepout_count=len(keepouts),
    )
