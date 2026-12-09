/**
 * Basemap selection and pure GeoJSON builders for the robotics cockpit map.
 * Mirrors nkz-module-gis-routing imagery rules (PNOA IGN in Spain, Esri outside).
 */
import type { LatLon } from '../lib/cesiumLive';

export type BasemapId = 'pnoa' | 'esri';

const REGION_TABLE: { id: 'spain' | 'eu'; bbox: [number, number, number, number]; imagery: BasemapId }[] = [
  { id: 'spain', bbox: [-18.5, 27.0, 5.0, 44.0], imagery: 'pnoa' },
  { id: 'eu', bbox: [-12.0, 34.0, 32.0, 62.0], imagery: 'esri' },
];

export function basemapFor(lon: number, lat: number): BasemapId {
  for (const r of REGION_TABLE) {
    const [w, s, e, n] = r.bbox;
    if (lon >= w && lon <= e && lat >= s && lat <= n) return r.imagery;
  }
  return 'esri';
}

const SOURCES: Record<BasemapId, { tiles: string[]; maxzoom: number; attribution: string }> = {
  pnoa: {
    tiles: [
      'https://www.ign.es/wmts/pnoa-ma?SERVICE=WMTS&REQUEST=GetTile&VERSION=1.0.0&LAYER=OI.OrthoimageCoverage&STYLE=default&FORMAT=image/jpeg&TILEMATRIXSET=GoogleMapsCompatible&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}',
    ],
    maxzoom: 19,
    attribution: 'PNOA - IGN',
  },
  esri: {
    tiles: [
      'https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
    ],
    maxzoom: 19,
    attribution: 'Esri World Imagery',
  },
};

export function rasterSource(id: BasemapId): {
  type: 'raster';
  tiles: string[];
  tileSize: number;
  maxzoom: number;
  attribution: string;
} {
  const src = SOURCES[id];
  return {
    type: 'raster',
    tiles: [...src.tiles],
    tileSize: 256,
    maxzoom: src.maxzoom,
    attribution: src.attribution,
  };
}

export interface GeoJsonFeatureCollection {
  type: 'FeatureCollection';
  features: GeoJsonFeature[];
}

export interface GeoJsonFeature {
  type: 'Feature';
  properties: Record<string, unknown>;
  geometry: {
    type: string;
    coordinates: unknown;
  };
}

function unwrapValue(field: unknown): unknown {
  if (field && typeof field === 'object' && 'value' in field) {
    return (field as { value: unknown }).value;
  }
  return field;
}

/** Normalize NGSI-LD AgriParcel entities (keyValues or normalized) into GeoJSON polygons. */
export function parcelsToFeatureCollection(rawEntities: readonly unknown[]): GeoJsonFeatureCollection {
  const features: GeoJsonFeature[] = [];
  for (const item of rawEntities) {
    if (!item || typeof item !== 'object') continue;
    const entity = item as Record<string, unknown>;
    const rawLoc = unwrapValue(entity.location);
    if (!rawLoc || typeof rawLoc !== 'object') continue;
    const loc = rawLoc as { type?: unknown; coordinates?: unknown };
    if (loc.type !== 'Polygon' && loc.type !== 'MultiPolygon') continue;
    if (!Array.isArray(loc.coordinates)) continue;
    const rawName = unwrapValue(entity.name);
    const label = typeof rawName === 'string' && rawName.trim() ? rawName.trim() : '';
    features.push({
      type: 'Feature',
      properties: {
        id: typeof entity.id === 'string' ? entity.id : '',
        name: label,
      },
      geometry: {
        type: loc.type,
        coordinates: loc.coordinates,
      },
    });
  }
  return { type: 'FeatureCollection', features };
}

/** Build a GeoJSON FeatureCollection containing the robot's live trail LineString. */
export function trailToFeatureCollection(trail: readonly LatLon[]): GeoJsonFeatureCollection {
  if (trail.length < 2) {
    return { type: 'FeatureCollection', features: [] };
  }
  return {
    type: 'FeatureCollection',
    features: [
      {
        type: 'Feature',
        properties: {},
        geometry: {
          type: 'LineString',
          coordinates: trail.map(([lat, lon]) => [lon, lat]),
        },
      },
    ],
  };
}
