/**
 * RobotMapLayer — headless Cesium `map-layer` slot for live robot tracking.
 *
 * Subscribes to the per-robot SSE streams (`/api/robotics/teleop/{uuid}/stream`)
 * for enrolled robots in the active tenant, updates their host Cesium entities
 * (position + compass heading orientation for `.glb` models) in place, draws a
 * bounded ground-clamped trail, and triggers `viewer.scene.requestRender()`.
 */
import React, { useEffect, useRef } from 'react';
import { useAuth, useViewer } from '@nekazari/sdk';
import { roboticsApi, streamUrl } from '../../services/roboticsApi';
import type { FleetRobot, LiveState } from '../../types/robotics';
import {
  LIVE_DATASOURCE_NAME,
  type CesiumDataSourceLike,
  type CesiumStaticLike,
  type CesiumViewerLike,
  type LatLon,
  fallbackMarkerId,
  trailEntityId,
  updateCesiumRobotPose,
} from '../../lib/cesiumLive';

const FLEET_REFRESH_MS = 60_000;

export interface RobotMapLayerProps {
  viewer?: CesiumViewerLike | null;
}

interface StreamHandle {
  source: EventSource;
  robot: Pick<FleetRobot, 'device_uuid' | 'name'>;
  trail: LatLon[];
}

export const RobotMapLayer: React.FC<RobotMapLayerProps> = ({ viewer: propViewer }) => {
  const { cesiumViewer } = useViewer();
  const auth = useAuth();
  const viewer = (propViewer ?? (cesiumViewer as CesiumViewerLike | null)) || null;
  const tenantIdRef = useRef<string | undefined>(undefined);
  tenantIdRef.current = auth.getTenantId();

  useEffect(() => {
    if (!viewer || viewer.isDestroyed?.()) return;
    const Cesium = (window as unknown as { Cesium?: CesiumStaticLike }).Cesium;
    if (!Cesium) return;

    let cancelled = false;
    const dataSource: CesiumDataSourceLike = new Cesium.CustomDataSource(LIVE_DATASOURCE_NAME);
    void viewer.dataSources?.add(dataSource);

    const handles = new Map<string, StreamHandle>();

    const applyLive = (handle: StreamHandle, live: LiveState | null | undefined) => {
      if (cancelled || viewer.isDestroyed?.()) return;
      const res = updateCesiumRobotPose(
        viewer,
        Cesium,
        dataSource,
        handle.robot,
        live,
        handle.trail,
        tenantIdRef.current,
      );
      handle.trail = res.trail;
    };

    const syncStreams = async () => {
      let fleetRobots: FleetRobot[] = [];
      try {
        const res = await roboticsApi.listRobots();
        fleetRobots = res.robots ?? [];
      } catch {
        // Non-fatal: transient network error or user lacks robotics permission.
        return;
      }
      if (cancelled || viewer.isDestroyed?.()) return;

      const active = fleetRobots.filter((r) => r.enrollment !== null || r.live !== null);
      const activeIds = new Set(active.map((r) => r.device_uuid));

      // Close streams for unenrolled / removed robots.
      for (const [uuid, handle] of handles.entries()) {
        if (!activeIds.has(uuid)) {
          handle.source.close();
          handles.delete(uuid);
          dataSource.entities.removeById(fallbackMarkerId(uuid));
          dataSource.entities.removeById(trailEntityId(uuid));
          viewer.scene?.requestRender?.();
        }
      }

      // Open SSE streams for newly discovered enrolled robots.
      for (const robot of active) {
        const existing = handles.get(robot.device_uuid);
        if (existing) {
          existing.robot = { device_uuid: robot.device_uuid, name: robot.name };
          continue;
        }
        const source = new EventSource(streamUrl(robot.device_uuid), { withCredentials: true });
        const handle: StreamHandle = {
          source,
          robot: { device_uuid: robot.device_uuid, name: robot.name },
          trail: [],
        };
        source.addEventListener('state', (evt) => {
          try {
            const live = JSON.parse((evt as MessageEvent).data) as LiveState;
            applyLive(handle, live);
          } catch {
            // Malformed SSE frame: ignore and keep last valid pose.
          }
        });
        handles.set(robot.device_uuid, handle);
        if (robot.live) {
          applyLive(handle, robot.live);
        }
      }
    };

    void syncStreams();
    const refreshTimer = window.setInterval(() => {
      void syncStreams();
    }, FLEET_REFRESH_MS);

    return () => {
      cancelled = true;
      window.clearInterval(refreshTimer);
      for (const handle of handles.values()) {
        handle.source.close();
      }
      handles.clear();
      if (!viewer.isDestroyed?.()) {
        viewer.dataSources?.remove(dataSource, true);
        viewer.scene?.requestRender?.();
      }
    };
  }, [viewer]);

  return null;
};

export default RobotMapLayer;
