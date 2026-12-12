import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { useAuth } from '@nekazari/sdk';
import { Badge, Button, Card, DetailGrid, DetailItem, Inline, MetricCard, Stack } from '@nekazari/ui-kit';
import { ArrowLeft, Pencil } from 'lucide-react';
import { useRobotStream } from '../../hooks/useRobotStream';
import { appendTrailPoint, isValidCoord, type LatLon } from '../../lib/cesiumLive';
import { formatSpeedPair, heartbeatKey, linkKey, modeIntent, num } from '../../lib/format';
import { EstopButton } from '../EstopButton';
import { MissionDispatchPanel } from './MissionDispatchPanel';
import { RobotMapCanvas } from './RobotMapCanvas';

declare global {
  interface Window {
    __NKZ__OPEN_ENTITY_EDITOR__?: (entityId: string, entityType: string) => void;
  }
}

/**
 * Observe + assert-only E-Stop desktop cockpit (GIS-routing two-column layout):
 *   - Left sidebar: live telemetry KPIs, mission/implement/VRA summary and safety scope.
 *   - Right canvas: MapLibre orthophoto (PNOA / Esri) with tenant AgriParcel polygons,
 *     oriented robot marker and live trail.
 */
export const Cockpit: React.FC<{ uuid: string; name: string; onBack: () => void }> = ({ uuid, name, onBack }) => {
  const { t } = useTranslation('robotics');
  const auth = useAuth();
  const { live, linkUp } = useRobotStream(uuid);
  const tel = live?.telemetry ?? null;
  const ms = live?.mission_status ?? null;
  const asApplied = ms?.as_applied ?? null;
  const hb = heartbeatKey(live);
  const speed = formatSpeedPair(tel);

  const [trail, setTrail] = useState<LatLon[]>([]);

  useEffect(() => {
    setTrail([]);
  }, [uuid]);

  useEffect(() => {
    if (!isValidCoord(tel?.lat, tel?.lon)) return;
    const pt: LatLon = [tel!.lat as number, tel!.lon as number];
    setTrail((cur) => {
      const next = appendTrailPoint(cur, pt);
      return next.appended ? next.trail : cur;
    });
  }, [tel?.lat, tel?.lon]);

  const batteryValue =
    tel?.bms_voltage_v !== undefined && Number.isFinite(tel.bms_voltage_v)
      ? `${num(tel.battery_pct, 0)} % (${tel.bms_voltage_v.toFixed(1)} V)`
      : `${num(tel?.battery_pct, 0)} %`;

  const speedValue = speed.kmh === '—' ? '—' : `${speed.kmh} km/h (${speed.mps} m/s)`;
  const tenantId = auth.getTenantId();
  const canOpenEntityEditor =
    typeof window !== 'undefined' &&
    typeof window.__NKZ__OPEN_ENTITY_EDITOR__ === 'function' &&
    Boolean(tenantId);

  const handleEditEntity = () => {
    if (!canOpenEntityEditor || !tenantId) return;
    const entityId = `urn:ngsi-ld:ManufacturingMachine:${tenantId}:${uuid.toLowerCase()}`;
    window.__NKZ__OPEN_ENTITY_EDITOR__?.(entityId, 'ManufacturingMachine');
  };

  return (
    <Stack gap="inline">
      {/* Compact top bar: identity + live badges + Edit 3D + 2-step E-Stop */}
      <Inline justify="between" align="center" wrap>
        <Inline gap="stack" align="center" wrap>
          <Button variant="ghost" onClick={onBack} leadingIcon={<ArrowLeft size={16} />}>
            {t('cockpit.back')}
          </Button>
          <Stack gap="tight">
            <Inline gap="inline" align="center" wrap>
              <span className="text-nkz-xl font-semibold text-nkz-text-primary">{name}</span>
              <Badge intent={linkUp === false ? 'negative' : 'default'}>{t(linkKey(linkUp))}</Badge>
              <Badge intent={live?.online ? 'positive' : 'warning'}>
                {t(hb.key, { n: 'n' in hb ? hb.n : 0 })}
              </Badge>
              {live?.mode && <Badge intent={modeIntent(live.mode)}>{t(`mode.${live.mode}`)}</Badge>}
            </Inline>
            <span className="text-nkz-xs font-mono text-nkz-text-secondary break-all">{uuid}</span>
          </Stack>
        </Inline>
        <Inline gap="inline" align="center" wrap>
          {canOpenEntityEditor && (
            <Button variant="secondary" size="sm" onClick={handleEditEntity} leadingIcon={<Pencil size={14} />}>
              {t('cockpit.editEntity')}
            </Button>
          )}
          <EstopButton uuid={uuid} live={live} />
        </Inline>
      </Inline>

      {/* Desktop two-column split matching GIS-routing: left telemetry/params, right MapLibre map */}
      <div
        className="grid grid-cols-1 lg:grid-cols-4 gap-3"
        style={{ height: 'calc(100dvh - 11rem)', minHeight: '34rem' }}
      >
        <div className="lg:col-span-1 flex flex-col min-h-0 overflow-y-auto space-y-3 pr-1">
          <div className="grid grid-cols-2 gap-2">
            <MetricCard label={t('cockpit.speed')} value={speedValue} />
            <MetricCard label={t('cockpit.battery')} value={batteryValue} />
            <MetricCard label={t('cockpit.heading')} value={`${num(tel?.heading_deg, 0)}°`} />
            <MetricCard label={t('cockpit.position')} value={`${num(tel?.lat, 5)}, ${num(tel?.lon, 5)}`} />
          </div>

          <Card padding="md">
            <Stack gap="stack">
              <Inline justify="between" align="center" wrap>
                <span className="text-nkz-sm font-semibold text-nkz-text-primary">{t('cockpit.missionTitle')}</span>
                {ms?.service_state && (
                  <Badge intent={ms.service_state === 'FAULT' ? 'negative' : 'info'}>{ms.service_state}</Badge>
                )}
              </Inline>
              {ms ? (
                <Stack gap="inline">
                  <DetailGrid columns={2}>
                    <DetailItem label={t('cockpit.missionState')} value={ms.service_state ?? '—'} />
                    <DetailItem label={t('cockpit.implement')} value={ms.implement_id ?? '—'} />
                    <DetailItem label={t('cockpit.workFsm')} value={ms.work_fsm ?? '—'} />
                    <DetailItem label={t('cockpit.hitch')} value={ms.hitch_pos_pct != null ? `${num(ms.hitch_pos_pct, 0)} %` : '—'} />
                    <DetailItem label={t('cockpit.vraRate')} value={ms.vra_rate_pct != null ? `${num(ms.vra_rate_pct, 1)} %` : '—'} />
                    <DetailItem
                      label={t('cockpit.areaWorked')}
                      value={asApplied?.total_area_m2 != null ? `${num(asApplied.total_area_m2, 1)} m²` : '—'}
                    />
                    <DetailItem
                      label={t('cockpit.distance')}
                      value={asApplied?.total_distance_m != null ? `${num(asApplied.total_distance_m, 1)} m` : '—'}
                    />
                    <DetailItem
                      label={t('cockpit.meanVra')}
                      value={asApplied?.mean_vra_pct != null ? `${num(asApplied.mean_vra_pct, 1)} %` : '—'}
                    />
                  </DetailGrid>
                  {ms.last_error && (
                    <span className="text-nkz-xs font-mono text-nkz-danger">
                      {t('cockpit.lastError')}: {ms.last_error}
                    </span>
                  )}
                </Stack>
              ) : (
                <span className="text-nkz-sm text-nkz-text-secondary">{t('cockpit.missionEmpty')}</span>
              )}
            </Stack>
          </Card>

          <MissionDispatchPanel uuid={uuid} linkUp={linkUp} />

          <Card padding="md">
            <span className="text-nkz-xs text-nkz-text-secondary">{t('cockpit.scope')}</span>
          </Card>
        </div>

        <div
          className="lg:col-span-3 relative rounded-lg overflow-hidden border border-nkz-border bg-nkz-surface"
          style={{ minHeight: '24rem' }}
        >
          <RobotMapCanvas
            lat={tel?.lat}
            lon={tel?.lon}
            headingDeg={typeof tel?.heading_deg === 'number' ? tel.heading_deg : 0}
            mode={live?.mode}
            trail={trail}
            onClearTrail={() => setTrail([])}
          />
        </div>
      </div>
    </Stack>
  );
};
