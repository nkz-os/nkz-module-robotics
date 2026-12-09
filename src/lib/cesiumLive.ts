/**
 * Pure Cesium live-tracking helpers for enrolled robots.
 *
 * Updates existing host `ManufacturingMachine` entities (`machine-<entityId>`)
 * in place (preserving custom `.glb` models, labels and click selection) and
 * maintains a bounded ground-clamped trail polyline in a dedicated DataSource.
 * Calls `viewer.scene.requestRender()` on each telemetry update so the host
 * keeps `requestRenderMode: true` with near-zero idle GPU load.
 */
import type { FleetRobot, LiveState, RobotMode } from '../types/robotics';

export const MAX_TRAIL_POINTS = 200;
export const MIN_TRAIL_STEP_M = 0.25;
export const LIVE_DATASOURCE_NAME = 'nkz-robotics-live';

export type LatLon = [number, number];

export interface CesiumEntityLike {
  id: string;
  position?: unknown;
  orientation?: unknown;
  name?: string;
  point?: Record<string, unknown>;
  label?: Record<string, unknown>;
  polyline?: Record<string, unknown>;
}

export interface CesiumEntityCollectionLike {
  values?: CesiumEntityLike[];
  getById(id: string): CesiumEntityLike | undefined;
  add(options: Record<string, unknown>): CesiumEntityLike;
  removeById(id: string): boolean;
}

export interface CesiumDataSourceLike {
  name: string;
  entities: CesiumEntityCollectionLike;
}

export interface CesiumViewerLike {
  entities: CesiumEntityCollectionLike;
  dataSources?: {
    add(ds: CesiumDataSourceLike): Promise<CesiumDataSourceLike> | CesiumDataSourceLike;
    remove(ds: CesiumDataSourceLike, destroy?: boolean): boolean;
  };
  scene?: {
    requestRender?: () => void;
  };
  isDestroyed?: () => boolean;
}

export interface CesiumStaticLike {
  Cartesian3: {
    fromDegrees(lon: number, lat: number, height?: number): unknown;
    fromDegreesArray(coords: number[]): unknown;
  };
  Cartesian2: new (x: number, y: number) => unknown;
  HeadingPitchRoll: new (heading: number, pitch: number, roll: number) => unknown;
  Transforms: {
    headingPitchRollQuaternion(position: unknown, hpr: unknown): unknown;
  };
  Color: {
    WHITE: unknown;
    BLACK: unknown;
    fromCssColorString(css: string): unknown;
  };
  CustomDataSource: new (name?: string) => CesiumDataSourceLike;
  HeightReference?: { CLAMP_TO_GROUND?: unknown };
  LabelStyle?: { FILL_AND_OUTLINE?: unknown };
}

export function isValidCoord(lat: unknown, lon: unknown): boolean {
  if (typeof lat !== 'number' || typeof lon !== 'number') return false;
  if (!Number.isFinite(lat) || !Number.isFinite(lon)) return false;
  if (lat < -90 || lat > 90 || lon < -180 || lon > 180) return false;
  if (lat === 0 && lon === 0) return false;
  return true;
}

/** Fast equirectangular distance in meters (sub-0.1% error over farm extents). */
export function approxDistanceMeters(a: LatLon, b: LatLon): number {
  const meanLatRad = (((a[0] + b[0]) * 0.5) * Math.PI) / 180;
  const dy = (b[0] - a[0]) * 110540;
  const dx = (b[1] - a[1]) * 111320 * Math.cos(meanLatRad);
  return Math.hypot(dx, dy);
}

/**
 * Append a GPS sample to a bounded trail when the robot has moved at least
 * `minStepM` meters from the last recorded vertex.
 */
export function appendTrailPoint(
  trail: readonly LatLon[],
  point: LatLon,
  minStepM: number = MIN_TRAIL_STEP_M,
  maxPoints: number = MAX_TRAIL_POINTS,
): { trail: LatLon[]; appended: boolean } {
  const last = trail.length > 0 ? trail[trail.length - 1] : null;
  if (last && approxDistanceMeters(last, point) < minStepM) {
    return { trail: trail as LatLon[], appended: false };
  }
  const next = trail.length >= maxPoints ? [...trail.slice(-(maxPoints - 1)), point] : [...trail, point];
  return { trail: next, appended: true };
}

/**
 * Convert compass heading in degrees (0° = North, 90° = East, clockwise)
 * to Cesium ENU `HeadingPitchRoll.heading` in radians (0 = East, clockwise).
 */
export function compassHeadingToCesiumRad(headingDeg: unknown): number | null {
  if (typeof headingDeg !== 'number' || !Number.isFinite(headingDeg)) return null;
  const normalized = ((headingDeg % 360) + 360) % 360;
  return ((normalized - 90) * Math.PI) / 180;
}

export function trailColorHex(mode: RobotMode | null | undefined): string {
  switch (mode) {
    case 'ESTOP':
      return '#DC2626';
    case 'RECOVERY':
      return '#D97706';
    case 'AUTO':
    case 'MISSION':
      return '#059669';
    default:
      return '#2563EB';
  }
}

export function fallbackMarkerId(uuid: string): string {
  return `robotics-fallback-${uuid.toLowerCase()}`;
}

export function trailEntityId(uuid: string): string {
  return `robotics-trail-${uuid.toLowerCase()}`;
}

/**
 * Locate the host-rendered `ManufacturingMachine` entity in `viewer.entities`.
 * Tries the canonical `machine-urn:ngsi-ld:ManufacturingMachine:<tenant>:<uuid>`
 * ID first, then falls back to suffix matching `:<uuid>` under `machine-`.
 */
export function findHostMachineEntity(
  entities: CesiumEntityCollectionLike,
  uuid: string,
  tenantId?: string,
): CesiumEntityLike | undefined {
  const lowerUuid = uuid.toLowerCase();
  if (tenantId) {
    const exactId = `machine-urn:ngsi-ld:ManufacturingMachine:${tenantId}:${lowerUuid}`;
    const exact = entities.getById(exactId);
    if (exact) return exact;
  }
  const suffix = `:${lowerUuid}`;
  for (const entity of entities.values ?? []) {
    const id = typeof entity.id === 'string' ? entity.id.toLowerCase() : '';
    if (id.startsWith('machine-') && id.endsWith(suffix)) {
      return entity;
    }
  }
  return undefined;
}

export interface PoseUpdateResult {
  trail: LatLon[];
  rendered: boolean;
  usedHostEntity: boolean;
}

/**
 * Apply a live telemetry frame for one robot onto the Cesium viewer:
 * 1. Moves + orients the host `ManufacturingMachine` entity in place (keeping
 *    its `.glb` model, label, and click selection) or updates a fallback marker.
 * 2. Updates the ground-clamped live trail polyline in `dataSource`.
 * 3. Requests a single Cesium frame (`requestRender()`).
 */
export function updateCesiumRobotPose(
  viewer: CesiumViewerLike,
  Cesium: CesiumStaticLike,
  dataSource: CesiumDataSourceLike,
  robot: Pick<FleetRobot, 'device_uuid' | 'name'>,
  live: LiveState | null | undefined,
  currentTrail: readonly LatLon[],
  tenantId?: string,
): PoseUpdateResult {
  const tel = live?.telemetry;
  if (!tel || !isValidCoord(tel.lat, tel.lon)) {
    return { trail: currentTrail as LatLon[], rendered: false, usedHostEntity: false };
  }

  const lat = tel.lat as number;
  const lon = tel.lon as number;
  const position = Cesium.Cartesian3.fromDegrees(lon, lat, 0);
  const headingRad = compassHeadingToCesiumRad(tel.heading_deg);
  const orientation =
    headingRad !== null
      ? Cesium.Transforms.headingPitchRollQuaternion(position, new Cesium.HeadingPitchRoll(headingRad, 0, 0))
      : undefined;

  const hostEntity = findHostMachineEntity(viewer.entities, robot.device_uuid, tenantId);
  const fallbackId = fallbackMarkerId(robot.device_uuid);
  const color = Cesium.Color.fromCssColorString(trailColorHex(live?.mode));

  if (hostEntity) {
    hostEntity.position = position;
    if (orientation !== undefined) {
      hostEntity.orientation = orientation;
    }
    dataSource.entities.removeById(fallbackId);
  } else {
    const existingFallback = dataSource.entities.getById(fallbackId);
    if (existingFallback) {
      existingFallback.position = position;
      if (orientation !== undefined) {
        existingFallback.orientation = orientation;
      }
      if (existingFallback.point) {
        existingFallback.point.color = color;
      }
    } else {
      const hr = Cesium.HeightReference?.CLAMP_TO_GROUND;
      dataSource.entities.add({
        id: fallbackId,
        name: robot.name || robot.device_uuid,
        position,
        ...(orientation !== undefined ? { orientation } : {}),
        point: {
          pixelSize: 16,
          color,
          outlineColor: Cesium.Color.WHITE,
          outlineWidth: 2,
          ...(hr !== undefined ? { heightReference: hr } : {}),
        },
        label: {
          text: robot.name || robot.device_uuid,
          font: '13px sans-serif',
          fillColor: Cesium.Color.WHITE,
          outlineColor: Cesium.Color.BLACK,
          outlineWidth: 2,
          pixelOffset: new Cesium.Cartesian2(0, -28),
          ...(Cesium.LabelStyle?.FILL_AND_OUTLINE !== undefined
            ? { style: Cesium.LabelStyle.FILL_AND_OUTLINE }
            : {}),
          ...(hr !== undefined ? { heightReference: hr } : {}),
        },
      });
    }
  }

  const { trail: nextTrail } = appendTrailPoint(currentTrail, [lat, lon]);
  if (nextTrail.length >= 2) {
    const flatDegrees: number[] = [];
    for (const [pLat, pLon] of nextTrail) {
      flatDegrees.push(pLon, pLat);
    }
    const positions = Cesium.Cartesian3.fromDegreesArray(flatDegrees);
    const tId = trailEntityId(robot.device_uuid);
    const existingTrail = dataSource.entities.getById(tId);
    if (existingTrail?.polyline) {
      existingTrail.polyline.positions = positions;
      existingTrail.polyline.material = color;
    } else {
      dataSource.entities.add({
        id: tId,
        polyline: {
          positions,
          width: 3,
          clampToGround: true,
          material: color,
        },
      });
    }
  }

  viewer.scene?.requestRender?.();
  return { trail: nextTrail, rendered: true, usedHostEntity: Boolean(hostEntity) };
}
