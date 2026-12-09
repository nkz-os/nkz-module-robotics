import React, { useEffect, useMemo, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Badge, Button, Card, DetailGrid, DetailItem, Inline, MetricCard, MetricGrid, Stack } from '@nekazari/ui-kit';
import { ArrowLeft } from 'lucide-react';
import { useRobotStream } from '../../hooks/useRobotStream';
import { formatSpeedPair, heartbeatKey, linkKey, modeIntent, num } from '../../lib/format';
import { EstopButton } from '../EstopButton';

const MAX_TRACK_POINTS = 160;

/** Lightweight SVG tactical track: zero external tiles, renders recent GPS trail + heading arrow. */
const LiveTrackCanvas: React.FC<{
  trail: [number, number][];
  headingDeg: number;
  emptyLabel: string;
}> = ({ trail, headingDeg, emptyLabel }) => {
  const latest = trail.length > 0 ? trail[trail.length - 1] : null;
  const polyline = useMemo(() => {
    if (!latest || trail.length < 2) return '';
    const cosLat = Math.cos((latest[0] * Math.PI) / 180) || 1;
    const spanM = 35;
    return trail
      .map(([lat, lon]) => {
        const xM = (lon - latest[1]) * 111320 * cosLat;
        const yM = (lat - latest[0]) * 110540;
        const sx = 160 + (xM / spanM) * 140;
        const sy = 110 - (yM / spanM) * 95;
        return `${sx.toFixed(1)},${sy.toFixed(1)}`;
      })
      .join(' ');
  }, [trail, latest]);

  if (!latest) {
    return <span className="text-nkz-sm text-nkz-text-secondary">{emptyLabel}</span>;
  }

  return (
    <svg
      viewBox="0 0 320 220"
      className="w-full h-56 rounded-nkz-md bg-nkz-surface-sunken border border-nkz-border"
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

/** Observe + E-Stop assert-only. The platform sends no motion commands: the robot accepts none from the cloud. */
export const Cockpit: React.FC<{ uuid: string; name: string; onBack: () => void }> = ({ uuid, name, onBack }) => {
  const { t } = useTranslation('robotics');
  const { live, linkUp } = useRobotStream(uuid);
  const tel = live?.telemetry ?? null;
  const ms = live?.mission_status ?? null;
  const asApplied = ms?.as_applied ?? null;
  const hb = heartbeatKey(live);
  const speed = formatSpeedPair(tel);

  const [trail, setTrail] = useState<[number, number][]>([]);
  const lastCoord = useRef<[number, number] | null>(null);

  useEffect(() => {
    const lat = tel?.lat;
    const lon = tel?.lon;
    if (typeof lat !== 'number' || typeof lon !== 'number' || !Number.isFinite(lat) || !Number.isFinite(lon)) return;
    if (lat === 0 && lon === 0) return;
    const prev = lastCoord.current;
    if (prev && Math.abs(prev[0] - lat) < 1e-6 && Math.abs(prev[1] - lon) < 1e-6) return;
    const pt: [number, number] = [lat, lon];
    lastCoord.current = pt;
    setTrail((cur) => [...cur.slice(-(MAX_TRACK_POINTS - 1)), pt]);
  }, [tel?.lat, tel?.lon]);

  const batteryValue =
    tel?.bms_voltage_v !== undefined && Number.isFinite(tel.bms_voltage_v)
      ? `${num(tel.battery_pct, 0)} % (${tel.bms_voltage_v.toFixed(1)} V)`
      : `${num(tel?.battery_pct, 0)} %`;

  const speedValue = speed.kmh === '—' ? '—' : `${speed.kmh} km/h (${speed.mps} m/s)`;

  return (
    <Stack gap="section">
      <Inline justify="between" align="center" wrap>
        <Inline gap="stack" align="center">
          <Button variant="ghost" onClick={onBack} leadingIcon={<ArrowLeft size={16} />}>
            {t('cockpit.back')}
          </Button>
          <Stack gap="tight">
            <span className="text-nkz-xl font-semibold text-nkz-text-primary">{name}</span>
            <span className="text-nkz-xs font-mono text-nkz-text-secondary break-all">{uuid}</span>
          </Stack>
        </Inline>
        <EstopButton uuid={uuid} live={live} />
      </Inline>

      <Inline gap="inline" wrap>
        <Badge intent={linkUp === false ? 'negative' : 'default'}>{t(linkKey(linkUp))}</Badge>
        <Badge intent={live?.online ? 'positive' : 'warning'}>{t(hb.key, { n: 'n' in hb ? hb.n : 0 })}</Badge>
        {live?.mode && <Badge intent={modeIntent(live.mode)}>{t(`mode.${live.mode}`)}</Badge>}
      </Inline>

      <MetricGrid>
        <MetricCard label={t('cockpit.battery')} value={batteryValue} />
        <MetricCard label={t('cockpit.speed')} value={speedValue} />
        <MetricCard label={t('cockpit.heading')} value={`${num(tel?.heading_deg, 0)}°`} />
        <MetricCard label={t('cockpit.position')} value={`${num(tel?.lat, 5)}, ${num(tel?.lon, 5)}`} />
      </MetricGrid>

      <Card padding="md">
        <Stack gap="stack">
          <span className="text-nkz-sm font-semibold text-nkz-text-primary">{t('cockpit.trackTitle')}</span>
          <LiveTrackCanvas
            trail={trail}
            headingDeg={typeof tel?.heading_deg === 'number' ? tel.heading_deg : 0}
            emptyLabel={t('cockpit.trackEmpty')}
          />
        </Stack>
      </Card>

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
              <DetailGrid columns={3}>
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

      <Card padding="md">
        <span className="text-nkz-sm text-nkz-text-secondary">{t('cockpit.scope')}</span>
      </Card>
    </Stack>
  );
};
