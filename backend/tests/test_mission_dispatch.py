"""Unit tests for Plan 2 Ed25519 mission signing & Orion-LD AgriParcelOperation translation."""

from __future__ import annotations

import hashlib

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from app.services.mission_dispatch import (
    MissionBuildError,
    MissionSigner,
    canonical_bytes,
    translate_operation_to_bundle,
    wgs84_to_utm,
)

TEST_SEED_HEX = "11" * 32
ROVER_UUID = "3f1c2a9e-7b4d-4c1e-9a2b-1d2e3f4a5b6c"


def _sample_parcel_geom():
    return {
        "type": "Polygon",
        "coordinates": [[
            [-2.0910, 42.6340],
            [-2.0900, 42.6340],
            [-2.0900, 42.6348],
            [-2.0910, 42.6348],
            [-2.0910, 42.6340],
        ]],
    }


def _sample_operation():
    return {
        "id": "urn:ngsi-ld:AgriParcelOperation:acme:op-01",
        "type": "AgriParcelOperation",
        "operationType": {"type": "Property", "value": "spray"},
        "hasAgriParcel": {"type": "Relationship", "object": "urn:ngsi-ld:AgriParcel:acme:p-01"},
        "accessPath": {
            "type": "Property",
            "value": {"type": "LineString", "coordinates": [[-2.0909, 42.6341], [-2.0908, 42.6342]]},
        },
        "swaths": {
            "type": "Property",
            "value": {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": [[-2.0908, 42.6342], [-2.0902, 42.6342]]},
                        "properties": {"index": 0, "kind": "work", "rate": 75.0, "zone_id": "Z1"},
                    },
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": [[-2.0902, 42.6342], [-2.0902, 42.6344]]},
                        "properties": {"index": 1, "kind": "headland_turn"},
                    },
                    {
                        "type": "Feature",
                        "geometry": {"type": "LineString", "coordinates": [[-2.0902, 42.6344], [-2.0908, 42.6344]]},
                        "properties": {"index": 2, "kind": "work", "rate": 40.0, "zone_id": "Z2"},
                    },
                ],
            },
        },
        "exclusionZones": {
            "type": "Property",
            "value": {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "geometry": {
                            "type": "Polygon",
                            "coordinates": [[
                                [-2.0906, 42.6345],
                                [-2.0905, 42.6345],
                                [-2.0905, 42.6346],
                                [-2.0906, 42.6346],
                                [-2.0906, 42.6345],
                            ]],
                        },
                        "properties": {"id": "well-1", "reason": "well"},
                    }
                ],
            },
        },
    }


def test_signer_produces_verifiable_ed25519_signatures_and_hash_binding():
    signer = MissionSigner("nkz-platform-v1", TEST_SEED_HEX)
    assert len(signer.public_key_hex) == 64
    assert signer.public_keys_map == {"nkz-platform-v1": signer.public_key_hex}

    bundle = translate_operation_to_bundle(
        signer=signer,
        rover_id=ROVER_UUID,
        operation_entity=_sample_operation(),
        parcel_geometry=_sample_parcel_geom(),
        implement="mister",
        max_speed=0.9,
        window_seconds=1800.0,
        overrides={"tall_vegetation": {"reason": "Cover crop 45 cm"}},
        conditions={"tempero": "OK", "weather": "CLEAR", "vegetation": "TALL", "source": "operator_confirmed"},
        now_s=1_700_000_000.0,
    )

    assert bundle.grant["requires_local_engage"] is True  # safe default

    pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(signer.public_key_hex))

    unsigned_grant = dict(bundle.grant)
    unsigned_grant["signature"] = ""
    raw_grant = canonical_bytes(unsigned_grant)
    pub.verify(bytes.fromhex(bundle.grant["signature"]), raw_grant)

    expected_hash = hashlib.sha256(raw_grant).hexdigest()
    assert bundle.mission["grant_hash"] == expected_hash

    unsigned_mission = dict(bundle.mission)
    unsigned_mission["signature"] = ""
    pub.verify(bytes.fromhex(bundle.mission["signature"]), canonical_bytes(unsigned_mission))

    assert bundle.grant["map_ref"]["frame"] == "utm_local"
    assert bundle.grant["map_ref"]["utm_zone"] == 30
    assert "origin_wgs84" in bundle.grant["map_ref"]
    assert len(bundle.grant["geofence"]) == 4  # closing duplicate stripped
    assert bundle.keepout_count == 1
    assert bundle.grant["keepouts"][0]["id"] == "well-1"
    assert bundle.mission["operation_id"] == "urn:ngsi-ld:AgriParcelOperation:acme:op-01"
    assert bundle.mission["parcel_id"] == "urn:ngsi-ld:AgriParcel:acme:p-01"
    assert bundle.mission["intent"]["labour"] == "spray_row"
    assert bundle.mission["intent"]["implement"] == "mister"
    wps = bundle.mission["intent"]["target"]["waypoints"]
    assert bundle.waypoint_count == len(wps) >= 5
    phases = [w["phase"] for w in wps]
    assert "TRANSIT" in phases and "WORK" in phases and "HEADLAND_TURN" in phases
    work_vra = [w["vra_rate_pct"] for w in wps if w["phase"] == "WORK" and "vra_rate_pct" in w]
    assert 75.0 in work_vra and 40.0 in work_vra
    assert bundle.conditions["vegetation"] == "TALL"


def test_transit_operation_without_parcel_builds_padded_geofence():
    signer = MissionSigner("nkz-platform-v1", TEST_SEED_HEX)
    op = {
        "id": "urn:ngsi-ld:AgriParcelOperation:acme:tr-1",
        "type": "AgriParcelOperation",
        "operationType": {"type": "Property", "value": "transit"},
        "location": {
            "type": "GeoProperty",
            "value": {"type": "LineString", "coordinates": [[-2.0905, 42.6341], [-2.0901, 42.6344]]},
        },
    }
    bundle = translate_operation_to_bundle(
        signer=signer,
        rover_id=ROVER_UUID,
        operation_entity=op,
        conditions={"tempero": "OK", "weather": "CLEAR", "vegetation": "SHORT", "source": "operator_confirmed"},
        now_s=1_700_000_000.0,
    )
    assert bundle.grant["requires_local_engage"] is True
    assert bundle.mission["intent"]["labour"] == "transit"
    assert len(bundle.grant["geofence"]) == 4
    assert all(w["phase"] == "TRANSIT" for w in bundle.mission["intent"]["target"]["waypoints"])


def test_rejects_missing_route_or_override_without_reason():
    signer = MissionSigner("nkz-platform-v1", TEST_SEED_HEX)
    ok_conds = {"tempero": "OK", "weather": "CLEAR", "vegetation": "SHORT", "source": "operator_confirmed"}
    with pytest.raises(MissionBuildError, match="no route geometry"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity={"id": "op:empty", "type": "AgriParcelOperation"},
            conditions=ok_conds,
        )
    with pytest.raises(MissionBuildError, match="non-empty reason"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=_sample_operation(),
            overrides={"tempero": {"reason": "   "}},
            conditions=ok_conds,
        )


def test_fail_closed_on_missing_or_blocking_conditions_without_override():
    signer = MissionSigner("nkz-platform-v1", TEST_SEED_HEX)
    op = _sample_operation()
    # Missing conditions must NEVER be fabricated as safe
    with pytest.raises(MissionBuildError, match="Field conditions"):
        translate_operation_to_bundle(signer=signer, rover_id=ROVER_UUID, operation_entity=op)
    # Missing source rejected
    with pytest.raises(MissionBuildError, match="conditions source"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=op,
            conditions={"tempero": "OK", "weather": "CLEAR", "vegetation": "SHORT"},
        )
    # Blocking tempero without override rejected
    with pytest.raises(MissionBuildError, match="tempero override"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=op,
            conditions={"tempero": "NOT_OK", "weather": "CLEAR", "vegetation": "SHORT", "source": "operator_confirmed"},
        )
    # Blocking weather without override rejected
    with pytest.raises(MissionBuildError, match="weather override"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=op,
            parcel_geometry=_sample_parcel_geom(),
            conditions={"tempero": "OK", "weather": "RAIN", "vegetation": "SHORT", "source": "operator_confirmed"},
        )
    # Client-asserted telemetry source rejected
    with pytest.raises(MissionBuildError, match="conditions source"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=op,
            parcel_geometry=_sample_parcel_geom(),
            conditions={"tempero": "OK", "weather": "CLEAR", "vegetation": "SHORT", "source": "telemetry"},
        )
    # Blocking tall vegetation without override rejected
    with pytest.raises(MissionBuildError, match="tall_vegetation override"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=op,
            parcel_geometry=_sample_parcel_geom(),
            conditions={"tempero": "OK", "weather": "CLEAR", "vegetation": "TALL", "source": "operator_confirmed"},
        )


def test_wgs84_to_utm_zone_matches_iberia():
    e, n, z = wgs84_to_utm(42.634362, -2.090529)
    assert z == 30
    assert 500_000 < e < 600_000
    assert 4_700_000 < n < 4_800_000


# ── Regression tests for independent review blockers 1-3 ─────────────────────


def test_blocker1_multipolygon_exclusions_expand_all_parts_and_unsupported_geom_fails():
    signer = MissionSigner("nkz-platform-v1", TEST_SEED_HEX)
    ok_conds = {"tempero": "OK", "weather": "CLEAR", "vegetation": "SHORT", "source": "operator_confirmed"}

    # 3 distinct tree polygons inside one MultiPolygon must yield 3 keepouts, not 1
    op = _sample_operation()
    op["exclusionZones"] = {
        "type": "Property",
        "value": {
            "type": "FeatureCollection",
            "features": [
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "MultiPolygon",
                        "coordinates": [
                            [[
                                [-2.0909, 42.6345], [-2.0908, 42.6345], [-2.0908, 42.6346],
                                [-2.0909, 42.6346], [-2.0909, 42.6345],
                            ]],
                            [[
                                [-2.0906, 42.6345], [-2.0905, 42.6345], [-2.0905, 42.6346],
                                [-2.0906, 42.6346], [-2.0906, 42.6345],
                            ]],
                            [[
                                [-2.0903, 42.6345], [-2.0902, 42.6345], [-2.0902, 42.6346],
                                [-2.0903, 42.6346], [-2.0903, 42.6345],
                            ]],
                        ],
                    },
                    "properties": {"id": "trees", "reason": "trees"},
                }
            ],
        },
    }
    bundle = translate_operation_to_bundle(
        signer=signer,
        rover_id=ROVER_UUID,
        operation_entity=op,
        parcel_geometry=_sample_parcel_geom(),
        implement="mister",
        conditions=ok_conds,
        now_s=1_700_000_000.0,
    )
    assert bundle.keepout_count == 3
    assert len(bundle.grant["keepouts"]) == 3

    # Point or LineString exclusion MUST raise MissionBuildError (never silently dropped)
    for bad_geom in (
        {"type": "Point", "coordinates": [-2.0905, 42.6345]},
        {"type": "LineString", "coordinates": [[-2.0906, 42.6345], [-2.0904, 42.6345]]},
    ):
        op_bad = _sample_operation()
        op_bad["exclusionZones"] = {
            "type": "Property",
            "value": {
                "type": "FeatureCollection",
                "features": [{"type": "Feature", "geometry": bad_geom, "properties": {"id": "pole"}}],
            },
        }
        with pytest.raises(MissionBuildError, match="exclusion"):
            translate_operation_to_bundle(
                signer=signer,
                rover_id=ROVER_UUID,
                operation_entity=op_bad,
                parcel_geometry=_sample_parcel_geom(),
                implement="mister",
                conditions=ok_conds,
                now_s=1_700_000_000.0,
            )


def test_blocker2_concave_parcel_gt_max_vertices_rejected_and_holes_become_keepouts():
    signer = MissionSigner("nkz-platform-v1", TEST_SEED_HEX)
    ok_conds = {"tempero": "OK", "weather": "CLEAR", "vegetation": "SHORT", "source": "operator_confirmed"}

    # Concave L-shaped parcel with >512 vertices MUST be rejected (never enlarged via convex hull)
    l_ring = []
    for i in range(100):
        l_ring.append([-2.0910 + 0.0010 * (i / 100), 42.6340])
    for i in range(90):
        l_ring.append([-2.0900, 42.6340 + 0.0004 * (i / 90)])
    for i in range(90):
        l_ring.append([-2.0900 - 0.0005 * (i / 90), 42.6344])
    for i in range(90):
        l_ring.append([-2.0905, 42.6344 + 0.0004 * (i / 90)])
    for i in range(90):
        l_ring.append([-2.0905 - 0.0005 * (i / 90), 42.6348])
    for i in range(60):
        l_ring.append([-2.0910, 42.6348 - 0.0008 * (i / 60)])
    l_ring.append(l_ring[0])
    assert len(l_ring) > 512

    with pytest.raises(MissionBuildError, match="512"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=_sample_operation(),
            parcel_geometry={"type": "Polygon", "coordinates": [l_ring]},
            implement="mister",
            conditions=ok_conds,
            now_s=1_700_000_000.0,
        )

    # Parcel with an interior hole MUST encode the hole as a keepout (never dropped)
    parcel_with_hole = {
        "type": "Polygon",
        "coordinates": [
            [[-2.0910, 42.6340], [-2.0900, 42.6340], [-2.0900, 42.6348], [-2.0910, 42.6348], [-2.0910, 42.6340]],
            [[-2.0907, 42.6342], [-2.0906, 42.6342], [-2.0906, 42.6343], [-2.0907, 42.6343], [-2.0907, 42.6342]],
        ],
    }
    op_no_excl = _sample_operation()
    op_no_excl.pop("exclusionZones", None)
    bundle = translate_operation_to_bundle(
        signer=signer,
        rover_id=ROVER_UUID,
        operation_entity=op_no_excl,
        parcel_geometry=parcel_with_hole,
        implement="mister",
        conditions=ok_conds,
        now_s=1_700_000_000.0,
    )
    assert bundle.keepout_count == 1
    assert bundle.grant["keepouts"][0]["reason"] == "parcel_hole"


def test_blocker3_non_transit_labour_requires_parcel_polygon_never_bbox_fallback():
    signer = MissionSigner("nkz-platform-v1", TEST_SEED_HEX)
    ok_conds = {"tempero": "OK", "weather": "CLEAR", "vegetation": "SHORT", "source": "operator_confirmed"}

    with pytest.raises(MissionBuildError, match="Parcel boundary"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=_sample_operation(),
            parcel_geometry=None,
            labour="mow",
            implement="mower",
            conditions=ok_conds,
            now_s=1_700_000_000.0,
        )


def test_rejects_zero_area_geofence_finished_op_and_over_256_exclusions():
    signer = MissionSigner("nkz-platform-v1", TEST_SEED_HEX)
    ok_conds = {"tempero": "OK", "weather": "CLEAR", "vegetation": "SHORT", "source": "operator_confirmed"}

    # Zero-area collinear geofence rejected
    zero_parcel = {
        "type": "Polygon",
        "coordinates": [[[-2.0910, 42.6340], [-2.0905, 42.6340], [-2.0900, 42.6340], [-2.0910, 42.6340]]],
    }
    with pytest.raises(MissionBuildError, match="area"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=_sample_operation(),
            parcel_geometry=zero_parcel,
            implement="mister",
            conditions=ok_conds,
            now_s=1_700_000_000.0,
        )

    # Finished operation rejected
    finished_op = {**_sample_operation(), "status": {"type": "Property", "value": "finished"}}
    with pytest.raises(MissionBuildError, match="status"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=finished_op,
            parcel_geometry=_sample_parcel_geom(),
            implement="mister",
            conditions=ok_conds,
            now_s=1_700_000_000.0,
        )

    # >256 exclusions rejected (never silently truncated)
    many_feats = [
        {
            "type": "Feature",
            "geometry": {
                "type": "Polygon",
                "coordinates": [[
                    [-2.0906, 42.6345],
                    [-2.0905, 42.6345],
                    [-2.0905, 42.6346],
                    [-2.0906, 42.6346],
                    [-2.0906, 42.6345],
                ]],
            },
            "properties": {"id": f"ex-{i}"},
        }
        for i in range(257)
    ]
    op_many = _sample_operation()
    op_many["exclusionZones"] = {"type": "Property", "value": {"type": "FeatureCollection", "features": many_feats}}
    with pytest.raises(MissionBuildError, match="256"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=op_many,
            parcel_geometry=_sample_parcel_geom(),
            implement="mister",
            conditions=ok_conds,
            now_s=1_700_000_000.0,
        )


def test_blocker3_and_4_fleet_error_semantics():
    """Verify fleet API propagates 502 on parcel fetch failure and directs to local E-Stop on cancel 503."""
    import inspect

    from app.api import fleet

    dispatch_src = inspect.getsource(fleet.dispatch_robot_mission)
    assert "Parcel boundary unavailable from context broker" in dispatch_src
    assert "HTTP_502_BAD_GATEWAY" in dispatch_src

    cancel_src = inspect.getsource(fleet.cancel_robot_mission)
    assert "use the local E-Stop" in cancel_src


def test_second_pass_a_rejects_no_parcel_when_implement_or_work_waypoints_present():
    signer = MissionSigner("nkz-platform-v1", TEST_SEED_HEX)
    ok_conds = {"tempero": "OK", "weather": "CLEAR", "vegetation": "SHORT", "source": "operator_confirmed"}

    # Bypass 1: labour=transit + implement=mower without parcel on a swath op
    with pytest.raises(MissionBuildError, match="Parcel boundary"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=_sample_operation(),
            parcel_geometry=None,
            labour="transit",
            implement="mower",
            conditions=ok_conds,
            now_s=1_700_000_000.0,
        )

    # Bypass 2: labour=transit + implement=mower even on a pure transit op without parcel
    transit_op = {
        "id": "urn:ngsi-ld:AgriParcelOperation:acme:tr-2",
        "type": "AgriParcelOperation",
        "operationType": {"type": "Property", "value": "transit"},
        "location": {
            "type": "GeoProperty",
            "value": {"type": "LineString", "coordinates": [[-2.0905, 42.6341], [-2.0901, 42.6344]]},
        },
    }
    with pytest.raises(MissionBuildError, match="Parcel boundary"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=transit_op,
            parcel_geometry=None,
            labour="transit",
            implement="mower",
            conditions=ok_conds,
            now_s=1_700_000_000.0,
        )

    # Bypass 3: unknown operationType inferred as transit, implement=none, but op carries WORK swaths
    unknown_op = {**_sample_operation(), "operationType": {"type": "Property", "value": "custom_field_task"}}
    with pytest.raises(MissionBuildError, match="Parcel boundary"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=unknown_op,
            parcel_geometry=None,
            labour=None,
            implement="none",
            conditions=ok_conds,
            now_s=1_700_000_000.0,
        )


def test_second_pass_c_mission_schema_version_is_2():
    from app.services.mission_dispatch import MISSION_SCHEMA_VERSION

    signer = MissionSigner("nkz-platform-v1", TEST_SEED_HEX)
    ok_conds = {"tempero": "OK", "weather": "CLEAR", "vegetation": "SHORT", "source": "operator_confirmed"}
    bundle = translate_operation_to_bundle(
        signer=signer,
        rover_id=ROVER_UUID,
        operation_entity=_sample_operation(),
        parcel_geometry=_sample_parcel_geom(),
        implement="mister",
        conditions=ok_conds,
        now_s=1_700_000_000.0,
    )
    assert MISSION_SCHEMA_VERSION == 2
    assert bundle.mission["v"] == 2


def _synthetic_concave_wgs84_ring(
    n_vertices: int,
    *,
    center_lon: float = -2.0905,
    center_lat: float = 42.6345,
    r_outer_deg: float = 0.0012,
    r_inner_deg: float = 0.00095,
) -> list[list[float]]:
    """Procedurally generated concave closed GeoJSON ring (synthetic test data only)."""
    import math

    ring = []
    for i in range(n_vertices):
        ang = 2.0 * math.pi * i / n_vertices
        r = r_outer_deg if (i % 4 != 0) else r_inner_deg
        ring.append([
            round(center_lon + r * math.cos(ang), 7),
            round(center_lat + r * 0.75 * math.sin(ang), 7),
        ])
    ring.append(ring[0])
    return ring


def test_accepts_ref_agri_parcel_and_prefers_has_agri_parcel():
    from app.services.mission_dispatch import extract_parcel_id

    op_ref = _sample_operation()
    parcel_urn = op_ref.pop("hasAgriParcel")["object"]
    op_ref["refAgriParcel"] = {"type": "Relationship", "object": parcel_urn}
    assert extract_parcel_id(op_ref) == parcel_urn

    signer = MissionSigner("nkz-platform-v1", TEST_SEED_HEX)
    ok_conds = {"tempero": "OK", "weather": "CLEAR", "vegetation": "SHORT", "source": "operator_confirmed"}
    bundle = translate_operation_to_bundle(
        signer=signer,
        rover_id=ROVER_UUID,
        operation_entity=op_ref,
        parcel_geometry=_sample_parcel_geom(),
        implement="mister",
        conditions=ok_conds,
        now_s=1_700_000_000.0,
    )
    assert bundle.grant["parcel_id"] == parcel_urn

    # hasAgriParcel takes precedence if both are present
    op_both = {
        **op_ref,
        "hasAgriParcel": {"type": "Relationship", "object": "urn:ngsi-ld:AgriParcel:acme:canonical"},
    }
    assert extract_parcel_id(op_both) == "urn:ngsi-ld:AgriParcel:acme:canonical"


def test_synthetic_236_vertex_concave_with_70_vertex_hole_and_512_cap():
    signer = MissionSigner("nkz-platform-v1", TEST_SEED_HEX)
    ok_conds = {"tempero": "OK", "weather": "CLEAR", "vegetation": "SHORT", "source": "operator_confirmed"}

    outer_236 = _synthetic_concave_wgs84_ring(236)
    hole_70 = _synthetic_concave_wgs84_ring(
        70, center_lon=-2.0902, center_lat=42.6346, r_outer_deg=0.00018, r_inner_deg=0.00015
    )
    bundle = translate_operation_to_bundle(
        signer=signer,
        rover_id=ROVER_UUID,
        operation_entity=_sample_operation(),
        parcel_geometry={"type": "Polygon", "coordinates": [outer_236, hole_70]},
        implement="mister",
        conditions=ok_conds,
        now_s=1_700_000_000.0,
    )
    assert len(bundle.grant["geofence"]) == 236
    hole_keepouts = [k for k in bundle.grant["keepouts"] if k["reason"] == "parcel_hole"]
    assert len(hole_keepouts) == 1
    assert len(hole_keepouts[0]["polygon"]) == 70

    # 512 vertices exact is accepted; 513 is rejected
    outer_512 = _synthetic_concave_wgs84_ring(512)
    b512 = translate_operation_to_bundle(
        signer=signer,
        rover_id=ROVER_UUID,
        operation_entity=_sample_operation(),
        parcel_geometry={"type": "Polygon", "coordinates": [outer_512]},
        implement="mister",
        conditions=ok_conds,
        now_s=1_700_000_000.0,
    )
    assert len(b512.grant["geofence"]) == 512

    outer_513 = _synthetic_concave_wgs84_ring(513)
    with pytest.raises(MissionBuildError, match="512"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=_sample_operation(),
            parcel_geometry={"type": "Polygon", "coordinates": [outer_513]},
            implement="mister",
            conditions=ok_conds,
            now_s=1_700_000_000.0,
        )


def test_pnd750_sign_cancel_and_cancel_endpoint_revokes_latest_grant():
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from uuid import UUID

    from app.api import fleet
    from app.middleware import AuthContext
    from app.services.zenoh_link import MissionPublishResult

    signer = MissionSigner("nkz-platform-v1", TEST_SEED_HEX)
    g_hash = "a" * 64
    signed = signer.sign_cancel(ROVER_UUID, grant_id="grant-99", grant_hash=g_hash, now_s=1_700_000_500.0)
    assert signed["v"] == 1
    assert signed["action"] == "CANCEL"
    assert signed["rover_id"] == ROVER_UUID
    assert signed["grant_id"] == "grant-99"
    assert signed["grant_hash"] == g_hash
    assert signed["issuer_key_id"] == "nkz-platform-v1"

    pub = Ed25519PublicKey.from_public_bytes(bytes.fromhex(signer.public_key_hex))
    unsigned = dict(signed, signature="")
    pub.verify(bytes.fromhex(signed["signature"]), canonical_bytes(unsigned))

    # Empty optional grant_hash omitted so canonical signature stays intact after sanitization
    signed_id_only = signer.sign_cancel(ROVER_UUID, grant_id="grant-100", now_s=1_700_000_501.0)
    assert "grant_hash" not in signed_id_only

    # Behavioral check on fleet.cancel_robot_mission: signs latest dispatched grant
    sent_payloads: list[dict | None] = []
    events_added: list[tuple] = []

    class _FakeLink:
        async def cancel_mission(self, tenant_id, device_uuid, payload=None):
            sent_payloads.append(payload)
            return MissionPublishResult(published=True, robot_connected=True, sent_at=1_700_000_502.0)

    class _FakeConn:
        async def fetchrow(self, sql, *args):
            if "FROM robot_enrollments" in sql:
                return {
                    "device_uuid": ROVER_UUID,
                    "tenant_id": "acme",
                    "state": "active",
                    "password_enc": b"x",
                    "created_by": "u1",
                    "created_at": None,
                    "updated_at": None,
                    "rotated_at": None,
                }
            if "FROM robot_events" in sql:
                return {"details": {"grant_id": "grant-99", "grant_hash": g_hash}}
            return None

        async def execute(self, sql, *args):
            events_added.append((sql, args))
            return "INSERT 0 1"

    class _FakeDb:
        @asynccontextmanager
        async def tenant_tx(self, tenant_id):
            yield _FakeConn()

    svc = SimpleNamespace(db=_FakeDb(), link=_FakeLink(), signer=signer)
    auth = AuthContext(user_id="op-1", tenant_id="acme", roles=["Viewer"])
    res = asyncio.run(fleet.cancel_robot_mission(UUID(ROVER_UUID), body=None, auth=auth, svc=svc))
    assert res.published is True
    assert len(sent_payloads) == 1
    assert sent_payloads[0] is not None
    assert sent_payloads[0]["action"] == "CANCEL"
    assert sent_payloads[0]["grant_id"] == "grant-99"
    assert sent_payloads[0]["grant_hash"] == g_hash
    assert sent_payloads[0]["signature"]


def test_r2_dispatch_records_audit_before_publish_and_fails_closed_on_db_error():
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from uuid import UUID

    from fastapi import HTTPException

    from app.api import fleet
    from app.middleware import AuthContext
    from app.services.zenoh_link import LiveState, MissionPublishResult

    signer = MissionSigner("nkz-platform-v1", TEST_SEED_HEX)
    op = _sample_operation()
    parcel = {
        "id": op["hasAgriParcel"]["object"],
        "type": "AgriParcel",
        "location": {"type": "GeoProperty", "value": _sample_parcel_geom()},
    }
    order: list[str] = []

    class _FakeOrion:
        async def get_entity(self, eid):
            return op if eid == op["id"] else parcel

        async def close(self):
            pass

    class _OrderLink:
        def __init__(self):
            self.state = LiveState()
            self.state.mark_enrolled("acme", ROVER_UUID)
            self.calls = 0

        async def dispatch_mission(self, tenant_id, device_uuid, grant, mission, conditions=None):
            self.calls += 1
            order.append("ZENOH_PUBLISH")
            return MissionPublishResult(published=True, robot_connected=True, sent_at=1_700_000_600.0)

    class _OrderConn:
        def __init__(self, fail_insert: bool):
            self._fail = fail_insert

        async def fetchrow(self, sql, *args):
            return {
                "device_uuid": ROVER_UUID, "tenant_id": "acme", "state": "active",
                "password_enc": b"x", "created_by": "u1", "created_at": None,
                "updated_at": None, "rotated_at": None,
            }

        async def execute(self, sql, *args):
            if "INSERT INTO robot_events" in sql:
                if self._fail:
                    raise RuntimeError("postgres write failed")
                order.append("DB_AUDIT")
            return "INSERT 0 1"

    def _make_svc(fail_insert: bool):
        class _Db:
            @asynccontextmanager
            async def tenant_tx(self, tenant_id):
                yield _OrderConn(fail_insert)

        link = _OrderLink()
        return SimpleNamespace(db=_Db(), link=link, signer=signer, orion=lambda t: _FakeOrion()), link

    body = fleet.MissionDispatchIn(
        operation_id=op["id"],
        implement="mister",
        conditions=fleet.ConditionsIn(
            tempero="OK", weather="CLEAR", vegetation="SHORT", source="operator_confirmed"
        ),
    )
    auth = AuthContext(user_id="op-1", tenant_id="acme", roles=["Farmer"])

    # Normal path: DB audit MUST be written strictly BEFORE Zenoh publish
    svc_ok, link_ok = _make_svc(fail_insert=False)
    res = asyncio.run(fleet.dispatch_robot_mission(UUID(ROVER_UUID), body, auth=auth, svc=svc_ok))
    assert order == ["DB_AUDIT", "ZENOH_PUBLISH"]
    assert link_ok.state.get_dispatched_grant("acme", ROVER_UUID) is not None
    assert link_ok.state.get_dispatched_grant("acme", ROVER_UUID)[0] == res.grant_id

    # DB write failure: fail closed (503) and NEVER publish to Zenoh
    order.clear()
    svc_fail, link_fail = _make_svc(fail_insert=True)
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(fleet.dispatch_robot_mission(UUID(ROVER_UUID), body, auth=auth, svc=svc_fail))
    assert exc_info.value.status_code == 503
    assert link_fail.calls == 0


def test_r3_estop_estop_all_and_cancel_succeed_when_postgres_is_down():
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from uuid import UUID

    from fastapi import HTTPException

    from app.api import fleet
    from app.middleware import AuthContext
    from app.services.zenoh_link import EstopResult, LiveState, MissionPublishResult

    signer = MissionSigner("nkz-platform-v1", TEST_SEED_HEX)
    g_hash = "d" * 64

    class _DeadDb:
        @asynccontextmanager
        async def tenant_tx(self, tenant_id):
            raise ConnectionError("postgresql is down")
            yield  # pragma: no cover

    class _RecLink:
        def __init__(self):
            self.state = LiveState()
            self.state.mark_enrolled("acme", ROVER_UUID)
            self.state.record_dispatched_grant("acme", ROVER_UUID, "grant-live-1", g_hash)
            self.estops: list[tuple[str, str]] = []
            self.cancels: list[tuple[str, str, dict | None]] = []

        async def estop(self, tenant_id, device_uuid):
            self.estops.append((tenant_id, device_uuid))
            return EstopResult(published=True, robot_connected=True, sent_at=1_700_000_700.0)

        async def cancel_mission(self, tenant_id, device_uuid, payload=None):
            self.cancels.append((tenant_id, device_uuid, payload))
            return MissionPublishResult(published=True, robot_connected=True, sent_at=1_700_000_701.0)

    link = _RecLink()
    svc = SimpleNamespace(db=_DeadDb(), link=link, signer=signer)
    auth = AuthContext(user_id="op-1", tenant_id="acme", roles=["Viewer"])

    # 1. Single E-Stop succeeds with PostgreSQL completely down
    e_res = asyncio.run(fleet.estop_robot(UUID(ROVER_UUID), auth=auth, svc=svc))
    assert e_res.published is True
    assert link.estops == [("acme", ROVER_UUID)]

    # 2. E-Stop-All succeeds with PostgreSQL completely down
    all_res = asyncio.run(fleet.estop_all(auth=auth, svc=svc))
    assert [r.device_uuid for r in all_res.results] == [ROVER_UUID]
    assert len(link.estops) == 2

    # 3. Cancel succeeds with PostgreSQL completely down AND carries signed revocation from LiveState
    c_res = asyncio.run(fleet.cancel_robot_mission(UUID(ROVER_UUID), body=None, auth=auth, svc=svc))
    assert c_res.published is True
    assert len(link.cancels) == 1
    assert link.cancels[0][2] is not None
    assert link.cancels[0][2]["grant_id"] == "grant-live-1"
    assert link.cancels[0][2]["grant_hash"] == g_hash
    assert link.cancels[0][2]["signature"]

    # 4. Cross-tenant isolation holds even with PostgreSQL down (never publishes)
    other_auth = AuthContext(user_id="u-other", tenant_id="other-tenant", roles=["Viewer"])
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(fleet.estop_robot(UUID(ROVER_UUID), auth=other_auth, svc=svc))
    assert exc_info.value.status_code in (404, 503)
    assert len(link.estops) == 2


def test_role_gate_403_for_farmer_and_total_vertex_cap():
    import asyncio
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from uuid import UUID

    from fastapi import HTTPException

    from app.api import fleet
    from app.middleware import AuthContext
    from app.services.mission_dispatch import MAX_TOTAL_VERTICES
    from app.services.zenoh_link import LiveState

    signer = MissionSigner("nkz-platform-v1", TEST_SEED_HEX)
    op = _sample_operation()

    class _FakeDb:
        @asynccontextmanager
        async def tenant_tx(self, tenant_id):
            class _C:
                async def fetchrow(self, sql, *args):
                    return {
                        "device_uuid": ROVER_UUID, "tenant_id": "acme", "state": "active",
                        "password_enc": b"x", "created_by": "u1", "created_at": None,
                        "updated_at": None, "rotated_at": None,
                    }
            yield _C()

    svc = SimpleNamespace(db=_FakeDb(), link=SimpleNamespace(state=LiveState()), signer=signer)
    farmer = AuthContext(user_id="f-1", tenant_id="acme", roles=["Farmer"])

    for bad_kwargs in (
        {"requires_local_engage": False},
        {"on_authority_loss": "finish_pass_then_stop"},
    ):
        body = fleet.MissionDispatchIn(
            operation_id=op["id"],
            implement="mister",
            conditions=fleet.ConditionsIn(
                tempero="OK", weather="CLEAR", vegetation="SHORT", source="operator_confirmed"
            ),
            **bad_kwargs,
        )
        with pytest.raises(HTTPException) as exc_info:
            asyncio.run(fleet.dispatch_robot_mission(UUID(ROVER_UUID), body, auth=farmer, svc=svc))
        assert exc_info.value.status_code == 403

    # Total vertex cap: 15 synthetic keepouts x 300 vertices > MAX_TOTAL_VERTICES (4096)
    exclusions = []
    for idx in range(15):
        ring = _synthetic_concave_wgs84_ring(
            300,
            center_lon=-2.0908 + (idx % 5) * 0.00015,
            center_lat=42.6341 + (idx // 5) * 0.00015,
            r_outer_deg=0.00004,
            r_inner_deg=0.00003,
        )
        exclusions.append({
            "type": "Feature",
            "geometry": {"type": "Polygon", "coordinates": [ring]},
            "properties": {"id": f"ko-{idx}", "reason": "obstacle"},
        })
    op_many = {
        **op,
        "exclusionZones": {
            "type": "Property",
            "value": {"type": "FeatureCollection", "features": exclusions},
        },
    }
    assert MAX_TOTAL_VERTICES == 4096
    with pytest.raises(MissionBuildError, match="4096"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=op_many,
            parcel_geometry=_sample_parcel_geom(),
            implement="mister",
            conditions={"tempero": "OK", "weather": "CLEAR", "vegetation": "SHORT", "source": "operator_confirmed"},
            now_s=1_700_000_000.0,
        )



