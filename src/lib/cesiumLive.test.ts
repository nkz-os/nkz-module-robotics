import { describe, expect, it, vi } from 'vitest';
import {
  MAX_TRAIL_POINTS,
  appendTrailPoint,
  approxDistanceMeters,
  compassHeadingToCesiumRad,
  fallbackMarkerId,
  findHostMachineEntity,
  isValidCoord,
  trailColorHex,
  trailEntityId,
  updateCesiumRobotPose,
  type CesiumDataSourceLike,
  type CesiumEntityCollectionLike,
  type CesiumEntityLike,
  type CesiumStaticLike,
  type CesiumViewerLike,
} from './cesiumLive';
import { moduleSlots } from '../slots';
import type { LiveState } from '../types/robotics';

function createEntityCollection(initial: CesiumEntityLike[] = []): CesiumEntityCollectionLike {
  const map = new Map<string, CesiumEntityLike>(initial.map((e) => [e.id, e]));
  return {
    get values() {
      return Array.from(map.values());
    },
    getById(id: string) {
      return map.get(id);
    },
    add(options: Record<string, unknown>) {
      const entity = options as unknown as CesiumEntityLike;
      map.set(entity.id, entity);
      return entity;
    },
    removeById(id: string) {
      return map.delete(id);
    },
  };
}

function createMockCesium(): CesiumStaticLike {
  return {
    Cartesian3: {
      fromDegrees: (lon: number, lat: number, height = 0) => ({ kind: 'Cartesian3', lon, lat, height }),
      fromDegreesArray: (coords: number[]) => ({ kind: 'DegreesArray', coords }),
    },
    Cartesian2: class {
      constructor(public x: number, public y: number) {}
    },
    HeadingPitchRoll: class {
      constructor(public heading: number, public pitch: number, public roll: number) {}
    },
    Transforms: {
      headingPitchRollQuaternion: (position: unknown, hpr: unknown) => ({ kind: 'Quaternion', position, hpr }),
    },
    Color: {
      WHITE: '#FFFFFF',
      BLACK: '#000000',
      fromCssColorString: (css: string) => ({ css }),
    },
    CustomDataSource: class {
      entities = createEntityCollection();
      constructor(public name: string = '') {}
    },
    HeightReference: { CLAMP_TO_GROUND: 1 },
    LabelStyle: { FILL_AND_OUTLINE: 2 },
  };
}

const SAMPLE_UUID = '11111111-2222-4333-8444-555555555555';

function makeLive(overrides: Partial<LiveState> = {}): LiveState {
  return {
    online: true,
    heartbeat_age_s: 0.4,
    vitals_age_ms: 100,
    mode: 'MANUAL',
    mode_at: 1700000000,
    telemetry: {
      lat: 42.5,
      lon: -2.1,
      heading_deg: 90,
      speed_kmh: 3.6,
      battery_pct: 90,
      lin_x: 1.0,
      ang_z: 0,
      ts: 1700000000,
    },
    ...overrides,
  };
}

describe('cesiumLive pure helpers', () => {
  it('validates coordinates and rejects (0,0) and out-of-range values', () => {
    expect(isValidCoord(42.5, -2.1)).toBe(true);
    expect(isValidCoord(0, 0)).toBe(false);
    expect(isValidCoord(91, 0)).toBe(false);
    expect(isValidCoord(42, -181)).toBe(false);
    expect(isValidCoord(Number.NaN, -2.1)).toBe(false);
    expect(isValidCoord(undefined, -2.1)).toBe(false);
  });

  it('converts compass heading degrees to Cesium ENU heading radians', () => {
    expect(compassHeadingToCesiumRad(90)).toBeCloseTo(0, 6);
    expect(compassHeadingToCesiumRad(180)).toBeCloseTo(Math.PI / 2, 6);
    expect(compassHeadingToCesiumRad(0)).toBeCloseTo(-Math.PI / 2, 6);
    expect(compassHeadingToCesiumRad(360)).toBeCloseTo(-Math.PI / 2, 6);
    expect(compassHeadingToCesiumRad(270)).toBeCloseTo(Math.PI, 6);
    expect(compassHeadingToCesiumRad(Number.NaN)).toBeNull();
    expect(compassHeadingToCesiumRad(undefined)).toBeNull();
  });

  it('deduplicates stationary jitter and caps trail length', () => {
    const start: [number, number] = [42.5, -2.1];
    const r1 = appendTrailPoint([], start);
    expect(r1.appended).toBe(true);
    expect(r1.trail).toHaveLength(1);

    // 5 cm shift -> ignored
    const tiny = appendTrailPoint(r1.trail, [42.5 + 0.0000004, -2.1]);
    expect(tiny.appended).toBe(false);
    expect(tiny.trail).toHaveLength(1);

    // ~1.1 m shift -> appended
    const moved = appendTrailPoint(r1.trail, [42.50001, -2.1]);
    expect(moved.appended).toBe(true);
    expect(moved.trail).toHaveLength(2);
    expect(approxDistanceMeters(start, [42.50001, -2.1])).toBeGreaterThan(1.0);

    // Capped at MAX_TRAIL_POINTS
    let trail: [number, number][] = [];
    for (let i = 0; i < MAX_TRAIL_POINTS + 25; i++) {
      trail = appendTrailPoint(trail, [42.5 + i * 0.00002, -2.1]).trail;
    }
    expect(trail).toHaveLength(MAX_TRAIL_POINTS);
  });

  it('maps robot modes to semantic trail colors', () => {
    expect(trailColorHex('ESTOP')).toBe('#DC2626');
    expect(trailColorHex('RECOVERY')).toBe('#D97706');
    expect(trailColorHex('MISSION')).toBe('#059669');
    expect(trailColorHex('AUTO')).toBe('#059669');
    expect(trailColorHex('MANUAL')).toBe('#2563EB');
    expect(trailColorHex(null)).toBe('#2563EB');
  });

  it('locates host machine entity by canonical ID or suffix fallback', () => {
    const entity: CesiumEntityLike = {
      id: `machine-urn:ngsi-ld:ManufacturingMachine:demo:${SAMPLE_UUID}`,
    };
    const collection = createEntityCollection([entity]);
    expect(findHostMachineEntity(collection, SAMPLE_UUID, 'demo')).toBe(entity);
    expect(findHostMachineEntity(collection, SAMPLE_UUID.toUpperCase())).toBe(entity);
    expect(findHostMachineEntity(collection, '00000000-0000-4000-8000-000000000000', 'demo')).toBeUndefined();
  });
});

describe('updateCesiumRobotPose', () => {
  it('updates host entity in place (preserving model), draws trail, and requests render', () => {
    const Cesium = createMockCesium();
    const hostEntity: CesiumEntityLike = {
      id: `machine-urn:ngsi-ld:ManufacturingMachine:demo:${SAMPLE_UUID}`,
      position: { kind: 'initial' },
    };
    const requestRender = vi.fn();
    const viewer: CesiumViewerLike = {
      entities: createEntityCollection([hostEntity]),
      scene: { requestRender },
    };
    const dataSource: CesiumDataSourceLike = new Cesium.CustomDataSource('nkz-robotics-live');
    const robot = { device_uuid: SAMPLE_UUID, name: 'Rover-01' };

    const first = updateCesiumRobotPose(viewer, Cesium, dataSource, robot, makeLive(), [], 'demo');
    expect(first.rendered).toBe(true);
    expect(first.usedHostEntity).toBe(true);
    expect(hostEntity.position).toEqual({ kind: 'Cartesian3', lon: -2.1, lat: 42.5, height: 0 });
    expect(hostEntity.orientation).toBeDefined();
    expect(dataSource.entities.getById(fallbackMarkerId(SAMPLE_UUID))).toBeUndefined();
    expect(dataSource.entities.getById(trailEntityId(SAMPLE_UUID))).toBeUndefined();
    expect(requestRender).toHaveBeenCalledTimes(1);

    // Move ~2 m north in ESTOP -> creates red polyline trail
    const second = updateCesiumRobotPose(
      viewer,
      Cesium,
      dataSource,
      robot,
      makeLive({
        mode: 'ESTOP',
        telemetry: { lat: 42.50002, lon: -2.1, heading_deg: 0, speed_kmh: 0, battery_pct: 90, lin_x: 0, ang_z: 0, ts: 2 },
      }),
      first.trail,
      'demo',
    );
    expect(second.trail).toHaveLength(2);
    const trailEntity = dataSource.entities.getById(trailEntityId(SAMPLE_UUID));
    expect(trailEntity?.polyline?.material).toEqual({ css: '#DC2626' });
    expect(requestRender).toHaveBeenCalledTimes(2);
  });

  it('creates fallback marker before host loads, then removes it once host entity exists', () => {
    const Cesium = createMockCesium();
    const requestRender = vi.fn();
    const viewer: CesiumViewerLike = {
      entities: createEntityCollection([]),
      scene: { requestRender },
    };
    const dataSource: CesiumDataSourceLike = new Cesium.CustomDataSource('nkz-robotics-live');
    const robot = { device_uuid: SAMPLE_UUID, name: 'Rover-01' };

    const r1 = updateCesiumRobotPose(viewer, Cesium, dataSource, robot, makeLive(), [], 'demo');
    expect(r1.usedHostEntity).toBe(false);
    expect(dataSource.entities.getById(fallbackMarkerId(SAMPLE_UUID))).toBeDefined();

    // Host loads ManufacturingMachine entity -> fallback removed on next update
    const hostEntity = viewer.entities.add({
      id: `machine-urn:ngsi-ld:ManufacturingMachine:demo:${SAMPLE_UUID}`,
    });
    const r2 = updateCesiumRobotPose(viewer, Cesium, dataSource, robot, makeLive(), r1.trail, 'demo');
    expect(r2.usedHostEntity).toBe(true);
    expect(hostEntity.position).toEqual({ kind: 'Cartesian3', lon: -2.1, lat: 42.5, height: 0 });
    expect(dataSource.entities.getById(fallbackMarkerId(SAMPLE_UUID))).toBeUndefined();
  });

  it('ignores invalid telemetry without triggering render', () => {
    const Cesium = createMockCesium();
    const requestRender = vi.fn();
    const viewer: CesiumViewerLike = { entities: createEntityCollection([]), scene: { requestRender } };
    const dataSource: CesiumDataSourceLike = new Cesium.CustomDataSource('nkz-robotics-live');
    const robot = { device_uuid: SAMPLE_UUID, name: 'Rover-01' };

    const res = updateCesiumRobotPose(
      viewer,
      Cesium,
      dataSource,
      robot,
      makeLive({ telemetry: { lat: 0, lon: 0 } }),
      [],
      'demo',
    );
    expect(res.rendered).toBe(false);
    expect(requestRender).not.toHaveBeenCalled();
  });

  it('registers RobotMapLayer in moduleSlots map-layer', () => {
    const layers = moduleSlots['map-layer'] ?? [];
    expect(layers).toHaveLength(1);
    expect(layers[0].id).toBe('robotics-live-map-layer');
    expect(layers[0].component).toBe('RobotMapLayer');
    expect(layers[0].localComponent).toBeDefined();
  });
});
