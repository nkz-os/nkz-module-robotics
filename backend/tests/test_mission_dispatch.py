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
            conditions={"tempero": "OK", "weather": "RAIN", "vegetation": "SHORT", "source": "telemetry"},
        )
    # Blocking tall vegetation without override rejected
    with pytest.raises(MissionBuildError, match="tall_vegetation override"):
        translate_operation_to_bundle(
            signer=signer,
            rover_id=ROVER_UUID,
            operation_entity=op,
            conditions={"tempero": "OK", "weather": "CLEAR", "vegetation": "TALL", "source": "operator_confirmed"},
        )


def test_wgs84_to_utm_zone_matches_iberia():
    e, n, z = wgs84_to_utm(42.634362, -2.090529)
    assert z == 30
    assert 500_000 < e < 600_000
    assert 4_700_000 < n < 4_800_000
