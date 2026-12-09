/**
 * RobotMapCanvas — MapLibre GL orthophoto map for the Robotics Cockpit.
 *
 * Mirrors nkz-module-gis-routing (PNOA IGN in Spain, Esri World Imagery outside),
 * overlays tenant AgriParcel polygons, renders a mode-colored live trail and an
 * oriented heading arrow for the active robot, and degrades to a lightweight SVG
 * tactical grid if WebGL / MapLibre cannot initialize.
 */
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Button, Inline } from '@nekazari/ui-kit';
import { Crosshair, LocateFixed, Trash2 } from 'lucide-react';
import type { Map as MapLibreMap, Marker as MapLibreMarker, GeoJSONSource } from 'maplibre-gl';

type GeoJsonData = Parameters<GeoJSONSource['setData']>[0];
import { isValidCoord, trailColorHex, type LatLon } from '../../lib/cesiumLive';
import {
  basemapFor,
  parcelsToFeatureCollection,
  rasterSource,
  trailToFeatureCollection,
  type BasemapId,
  type GeoJsonFeatureCollection,
} from '../../map/basemap';
import { injectMapCss } from '../../map/injectMapCss';
import { loadMapLibre } from '../../map/loadMapLibre';
import { roboticsApi } from '../../services/roboticsApi';
import type { RobotMode } from '../../types/robotics';

export interface RobotMapCanvasProps {
  lat: number | null | undefined;
  lon: number | null | undefined;
  headingDeg: number;
  mode: RobotMode | null | undefined;
  trail: readonly LatLon[];
  onClearTrail: () => void;
}

const DEFAULT_CENTER: [number, number] = [-2.09, 42.63];
const DEFAULT_ZOOM = 17;

/** Fallback SVG tactical track shown if WebGL / MapLibre fails to initialize. */
const FallbackTrackSvg: React.FC<{
  trail: readonly LatLon[];
  headingDeg: number;
  emptyLabel: string;
}> = ({ trail, headingDeg, emptyLabel }) => {
  const latest = trail.length > 0 ? trail[trail.length - 1] : null;
  const polyline = useMemo(() => {
    if (!latest || trail.length < 2) return '';
    const cosLat = Math.cos((latest[0] * Math.PI) / 180) || 1;
    const spanM = 35;
    return trail
      .map(([pLat, pLon]) => {
        const xM = (pLon - latest[1]) * 111320 * cosLat;
        const yM = (pLat - latest[0]) * 110540;
        const sx = 160 + (xM / spanM) * 140;
        const sy = 110 - (yM / spanM) * 95;
        return `${sx.toFixed(1)},${sy.toFixed(1)}`;
      })
      .join(' ');
  }, [trail, latest]);

  if (!latest) {
    return (
      <div
        className="flex items-center justify-center w-full h-full text-nkz-sm text-nkz-text-secondary"
        style={{ minHeight: '20rem' }}
      >
        {emptyLabel}
      </div>
    );
  }

  return (
    <svg
      viewBox="0 0 320 220"
      className="w-full h-full bg-nkz-surface-sunken"
      style={{ minHeight: '20rem' }}
      role="img"
      aria-label="Live robot track"
    >
      {[60, 110, 160, 210, 260].map((x) => (
        <line key={`x-${x}`} x1={x} y1={0} x2={x} y2={220} stroke="currentColor" strokeOpacity={0.12} strokeDasharray="3 3" />
      ))}
      {[40, 110, 180].map((y) => (
        <line key={`y-${y}`} x1={0} y1={y} x2={320} y2={y} stroke="currentColor" strokeOpacity={0.12} strokeDasharray="3 3" />
      ))}
      <text x={156} y={14} fontSize="11" fontWeight="700" fill="currentColor" opacity={0.6}>
        N
      </text>
      {polyline && (
        <polyline
          points={polyline}
          fill="none"
          stroke="var(--nkz-color-info, #2563EB)"
          strokeWidth={2.5}
          strokeLinecap="round"
          strokeLinejoin="round"
        />
      )}
      <g transform={`translate(160, 110) rotate(${Number.isFinite(headingDeg) ? headingDeg : 0})`}>
        <polygon points="0,-12 8,9 0,4 -8,9" fill="var(--nkz-color-success, #059669)" stroke="currentColor" strokeWidth={1.5} />
      </g>
    </svg>
  );
};

const SVG_NS = 'http://www.w3.org/2000/svg';

function createRobotMarkerElement(color: string): HTMLDivElement {
  const el = document.createElement('div');
  el.style.width = '34px';
  el.style.height = '34px';
  el.style.display = 'flex';
  el.style.alignItems = 'center';
  el.style.justifyContent = 'center';
  el.style.pointerEvents = 'none';

  const svg = document.createElementNS(SVG_NS, 'svg');
  svg.setAttribute('width', '34');
  svg.setAttribute('height', '34');
  svg.setAttribute('viewBox', '0 0 34 34');
  svg.setAttribute('aria-hidden', 'true');

  const circle = document.createElementNS(SVG_NS, 'circle');
  circle.setAttribute('cx', '17');
  circle.setAttribute('cy', '17');
  circle.setAttribute('r', '14');
  circle.setAttribute('fill', color);
  circle.setAttribute('fill-opacity', '0.22');
  circle.setAttribute('stroke', color);
  circle.setAttribute('stroke-width', '2');

  const poly = document.createElementNS(SVG_NS, 'polygon');
  poly.setAttribute('points', '17,4 25,26 17,21 9,26');
  poly.setAttribute('fill', color);
  poly.setAttribute('stroke', '#FFFFFF');
  poly.setAttribute('stroke-width', '2');
  poly.setAttribute('stroke-linejoin', 'round');

  svg.appendChild(circle);
  svg.appendChild(poly);
  el.appendChild(svg);
  return el;
}

function updateMarkerColor(el: HTMLDivElement, color: string): void {
  const circle = el.querySelector('circle');
  const poly = el.querySelector('polygon');
  if (circle) {
    circle.setAttribute('fill', color);
    circle.setAttribute('stroke', color);
  }
  if (poly) {
    poly.setAttribute('fill', color);
  }
}

export const RobotMapCanvas: React.FC<RobotMapCanvasProps> = ({
  lat,
  lon,
  headingDeg,
  mode,
  trail,
  onClearTrail,
}) => {
  const { t } = useTranslation('robotics');
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<MapLibreMap | null>(null);
  const markerRef = useRef<MapLibreMarker | null>(null);
  const markerElRef = useRef<HTMLDivElement | null>(null);
  const mapLibreRef = useRef<typeof import('maplibre-gl') | null>(null);
  const basemapIdRef = useRef<BasemapId>('pnoa');
  const hasCenteredRef = useRef(false);

  const [mapReady, setMapReady] = useState(false);
  const [follow, setFollow] = useState(true);
  const [mapError, setMapError] = useState(false);
  const [parcels, setParcels] = useState<GeoJsonFeatureCollection>({ type: 'FeatureCollection', features: [] });

  const followRef = useRef(follow);
  followRef.current = follow;

  const hasFix = isValidCoord(lat, lon);
  const color = trailColorHex(mode);

  // Load tenant AgriParcel polygons once for farm boundary context.
  useEffect(() => {
    let cancelled = false;
    roboticsApi.listParcels().then((raw) => {
      if (!cancelled) {
        setParcels(parcelsToFeatureCollection(raw));
      }
    });
    return () => {
      cancelled = true;
    };
  }, []);

  // Initialize MapLibre GL map once.
  useEffect(() => {
    const container = containerRef.current;
    if (!container) return;

    let cancelled = false;
    injectMapCss();

    loadMapLibre()
      .then((maplibregl) => {
        if (cancelled || !containerRef.current) return;
        mapLibreRef.current = maplibregl;

        const initLon = isValidCoord(lat, lon) ? (lon as number) : DEFAULT_CENTER[0];
        const initLat = isValidCoord(lat, lon) ? (lat as number) : DEFAULT_CENTER[1];
        const initialBasemap = basemapFor(initLon, initLat);
        basemapIdRef.current = initialBasemap;

        const map = new maplibregl.Map({
          container: containerRef.current,
          center: [initLon, initLat],
          zoom: DEFAULT_ZOOM,
          style: {
            version: 8,
            sources: {
              basemap: rasterSource(initialBasemap),
            },
            layers: [
              { id: 'basemap', type: 'raster', source: 'basemap' },
            ],
          },
        });

        map.addControl(new maplibregl.NavigationControl({ visualizePitch: false }), 'top-right');
        map.addControl(new maplibregl.ScaleControl({ maxWidth: 120, unit: 'metric' }), 'bottom-right');

        // Stop auto-follow when operator manually pans the map.
        map.on('dragstart', () => {
          setFollow(false);
        });

        map.on('load', () => {
          if (cancelled) return;
          map.addSource('parcels', {
            type: 'geojson',
            data: parcels as unknown as GeoJsonData,
          });
          map.addLayer({
            id: 'parcels-fill',
            type: 'fill',
            source: 'parcels',
            paint: {
              'fill-color': '#F59E0B',
              'fill-opacity': 0.14,
            },
          });
          map.addLayer({
            id: 'parcels-outline',
            type: 'line',
            source: 'parcels',
            paint: {
              'line-color': '#F59E0B',
              'line-width': 2,
            },
          });

          map.addSource('robot-trail', {
            type: 'geojson',
            data: trailToFeatureCollection(trail) as unknown as GeoJsonData,
          });
          map.addLayer({
            id: 'robot-trail-line',
            type: 'line',
            source: 'robot-trail',
            layout: { 'line-cap': 'round', 'line-join': 'round' },
            paint: {
              'line-color': color,
              'line-width': 4,
            },
          });

          setMapReady(true);
        });

        mapRef.current = map;
      })
      .catch((err) => {
        console.warn('[robotics:map] MapLibre initialization failed, using tactical fallback:', err);
        if (!cancelled) setMapError(true);
      });

    return () => {
      cancelled = true;
      setMapReady(false);
      markerRef.current?.remove();
      markerRef.current = null;
      markerElRef.current = null;
      mapRef.current?.remove();
      mapRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Push AgriParcel polygons when fetched or once the map finishes loading.
  useEffect(() => {
    const map = mapRef.current;
    if (!map || !mapReady) return;
    const src = map.getSource('parcels') as GeoJSONSource | undefined;
    src?.setData(parcels as unknown as GeoJsonData);
  }, [parcels, mapReady]);

  // Update robot marker, heading, trail polyline, and follow-camera on telemetry ticks.
  useEffect(() => {
    const map = mapRef.current;
    const maplibregl = mapLibreRef.current;
    if (!map || !maplibregl || !mapReady) return;

    const trailSrc = map.getSource('robot-trail') as GeoJSONSource | undefined;
    trailSrc?.setData(trailToFeatureCollection(trail) as unknown as GeoJsonData);
    if (map.getLayer('robot-trail-line')) {
      map.setPaintProperty('robot-trail-line', 'line-color', color);
    }

    if (!hasFix) return;
    const curLat = lat as number;
    const curLon = lon as number;

    // Switch imagery source automatically if robot coordinates are in another region.
    const desiredBasemap = basemapFor(curLon, curLat);
    if (desiredBasemap !== basemapIdRef.current) {
      basemapIdRef.current = desiredBasemap;
      if (map.getLayer('basemap')) map.removeLayer('basemap');
      if (map.getSource('basemap')) map.removeSource('basemap');
      map.addSource('basemap', rasterSource(desiredBasemap));
      map.addLayer({ id: 'basemap', type: 'raster', source: 'basemap' }, map.getLayer('parcels-fill') ? 'parcels-fill' : undefined);
    }

    if (!markerRef.current) {
      const el = createRobotMarkerElement(color);
      markerElRef.current = el;
      markerRef.current = new maplibregl.Marker({
        element: el,
        rotationAlignment: 'map',
        pitchAlignment: 'map',
      })
        .setLngLat([curLon, curLat])
        .setRotation(Number.isFinite(headingDeg) ? headingDeg : 0)
        .addTo(map);
    } else {
      markerRef.current.setLngLat([curLon, curLat]);
      markerRef.current.setRotation(Number.isFinite(headingDeg) ? headingDeg : 0);
      if (markerElRef.current) {
        updateMarkerColor(markerElRef.current, color);
      }
    }

    if (!hasCenteredRef.current) {
      hasCenteredRef.current = true;
      map.jumpTo({ center: [curLon, curLat], zoom: 18 });
    } else if (followRef.current) {
      map.easeTo({ center: [curLon, curLat], duration: 350 });
    }
  }, [lat, lon, hasFix, headingDeg, trail, color, mapReady]);

  const handleCenter = () => {
    const map = mapRef.current;
    if (!map || !hasFix) return;
    setFollow(true);
    map.easeTo({ center: [lon as number, lat as number], zoom: Math.max(map.getZoom(), 18), duration: 400 });
  };

  if (mapError) {
    return (
      <div className="relative w-full h-full">
        <FallbackTrackSvg trail={trail} headingDeg={headingDeg} emptyLabel={t('cockpit.trackEmpty')} />
      </div>
    );
  }

  return (
    <div className="relative w-full h-full">
      <div ref={containerRef} className="w-full h-full" style={{ minHeight: '24rem' }} />

      {/* Floating top-left controls (matching GIS-routing map toolbar) */}
      <div className="absolute top-2 left-2 z-10 rounded-md bg-nkz-surface/95 border border-nkz-border p-1.5 shadow-sm">
        <Inline gap="tight" align="center">
          <Button
            variant={follow ? 'primary' : 'ghost'}
            size="sm"
            onClick={() => setFollow((v) => !v)}
            leadingIcon={<LocateFixed size={14} />}
          >
            {t('cockpit.follow')}
          </Button>
          <Button
            variant="ghost"
            size="sm"
            onClick={handleCenter}
            disabled={!hasFix}
            leadingIcon={<Crosshair size={14} />}
          >
            {t('cockpit.center')}
          </Button>
          <Button
            variant="ghost"
            size="sm"
            onClick={onClearTrail}
            disabled={trail.length < 2}
            leadingIcon={<Trash2 size={14} />}
          >
            {t('cockpit.clearTrail')}
          </Button>
        </Inline>
      </div>

      {!hasFix && (
        <div className="pointer-events-none absolute bottom-4 left-3 z-10 rounded-md bg-nkz-surface/90 border border-nkz-border px-3 py-1.5 text-nkz-xs text-nkz-text-secondary">
          {t('cockpit.trackEmpty')}
        </div>
      )}
    </div>
  );
};

export default RobotMapCanvas;
