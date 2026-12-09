import { describe, expect, it } from 'vitest';
import {
  basemapFor,
  parcelsToFeatureCollection,
  rasterSource,
  trailToFeatureCollection,
} from './basemap';

describe('cockpit map basemap & GeoJSON helpers', () => {
  it('selects PNOA inside Spain and Esri outside', () => {
    expect(basemapFor(-2.09, 42.63)).toBe('pnoa');
    expect(basemapFor(2.35, 48.85)).toBe('esri');
    expect(basemapFor(-95.0, 39.0)).toBe('esri');
  });

  it('builds MapLibre raster source specs for PNOA and Esri', () => {
    const pnoa = rasterSource('pnoa');
    expect(pnoa.type).toBe('raster');
    expect(pnoa.tiles[0]).toContain('pnoa-ma');
    expect(pnoa.tileSize).toBe(256);

    const esri = rasterSource('esri');
    expect(esri.type).toBe('raster');
    expect(esri.tiles[0]).toContain('World_Imagery');
  });

  it('normalizes NGSI-LD AgriParcel entities (keyValues and normalized GeoProperty)', () => {
    const poly = {
      type: 'Polygon',
      coordinates: [[[-2.1, 42.6], [-2.0, 42.6], [-2.0, 42.7], [-2.1, 42.6]]],
    };
    const multi = {
      type: 'MultiPolygon',
      coordinates: [[[[0, 0], [1, 0], [1, 1], [0, 0]]]],
    };

    const fc = parcelsToFeatureCollection([
      { id: 'urn:ngsi-ld:AgriParcel:demo:p1', name: 'Parcel 1', location: poly },
      {
        id: 'urn:ngsi-ld:AgriParcel:demo:p2',
        name: { type: 'Property', value: 'Parcel 2' },
        location: { type: 'GeoProperty', value: multi },
      },
      // Point location & malformed items must be filtered out
      { id: 'urn:ngsi-ld:AgriParcel:demo:pt', location: { type: 'Point', coordinates: [-2.1, 42.6] } },
      null,
      {},
    ]);

    expect(fc.type).toBe('FeatureCollection');
    expect(fc.features).toHaveLength(2);
    expect(fc.features[0].properties.name).toBe('Parcel 1');
    expect(fc.features[0].geometry.type).toBe('Polygon');
    expect(fc.features[1].properties.name).toBe('Parcel 2');
    expect(fc.features[1].geometry.type).toBe('MultiPolygon');
  });

  it('builds a LineString feature collection only when trail has at least 2 points', () => {
    expect(trailToFeatureCollection([]).features).toHaveLength(0);
    expect(trailToFeatureCollection([[42.6, -2.1]]).features).toHaveLength(0);

    const fc = trailToFeatureCollection([
      [42.6, -2.1],
      [42.6001, -2.0999],
    ]);
    expect(fc.features).toHaveLength(1);
    expect(fc.features[0].geometry.type).toBe('LineString');
    expect(fc.features[0].geometry.coordinates).toEqual([
      [-2.1, 42.6],
      [-2.0999, 42.6001],
    ]);
  });
});
