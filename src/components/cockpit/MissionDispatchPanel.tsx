import React, { useEffect, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { Badge, Button, Card, Inline, Stack } from '@nekazari/ui-kit';
import { RefreshCw, Send, XCircle } from 'lucide-react';
import { cancelView } from '../../lib/format';
import { ApiError, roboticsApi } from '../../services/roboticsApi';
import type {
  AuthorityLossPolicy,
  MissionDispatchOut,
  MissionImplement,
  MissionLabour,
  PlannedOperationSummary,
  TemperoCondition,
  VegetationCondition,
  WeatherCondition,
} from '../../types/robotics';

interface Props {
  uuid: string;
  linkUp: boolean | null;
}

const LABOURS: MissionLabour[] = ['mow', 'seed', 'roll', 'spray_row', 'transit'];
const IMPLEMENTS: MissionImplement[] = ['none', 'mower', 'seeder', 'roller', 'mister'];
const POLICIES: AuthorityLossPolicy[] = ['stop_and_hold', 'disengage_stop_hold', 'finish_pass_then_stop'];
const TEMPERO_VALUES: TemperoCondition[] = ['OK', 'NOT_OK'];
const WEATHER_VALUES: WeatherCondition[] = ['CLEAR', 'CLOUDY', 'WINDY', 'RAIN', 'FOG', 'SNOW'];
const BAD_WEATHER: ReadonlySet<WeatherCondition> = new Set(['RAIN', 'FOG', 'SNOW']);
const VEGETATION_VALUES: VegetationCondition[] = ['SHORT', 'MEDIUM', 'TALL'];
const DONE_STATUSES = new Set(['finished', 'cancelled', 'completed', 'aborted']);

/**
 * Signed mission dispatcher backed by GIS-Routing AgriParcelOperations in Orion-LD.
 *
 * Safety invariants:
 *   - Hidden completely unless the platform exposes a configured Ed25519 issuer key.
 *   - Operation, labour, implement, and field conditions start UNSELECTED.
 *   - Blocking conditions require an explicit operator override reason before dispatch unlocks.
 *   - `requires_local_engage` defaults to `true`.
 *   - Cancel is NEVER disabled by `linkUp === false` and explicitly flags `robot_connected === false`.
 */
export const MissionDispatchPanel: React.FC<Props> = ({ uuid, linkUp }) => {
  const { t } = useTranslation('robotics');
  const [issuerReady, setIssuerReady] = useState<boolean | null>(null);
  const [ops, setOps] = useState<PlannedOperationSummary[]>([]);
  const [loadingOps, setLoadingOps] = useState(false);
  const [operationId, setOperationId] = useState('');
  const [labour, setLabour] = useState<MissionLabour | ''>('');
  const [implement, setImplement] = useState<MissionImplement | ''>('');
  const [policy, setPolicy] = useState<AuthorityLossPolicy>('stop_and_hold');
  const [maxSpeed, setMaxSpeed] = useState('0.8');
  const [windowMin, setWindowMin] = useState('60');
  const [requiresLocalEngage, setRequiresLocalEngage] = useState(true);

  const [tempero, setTempero] = useState<TemperoCondition | ''>('');
  const [weather, setWeather] = useState<WeatherCondition | ''>('');
  const [vegetation, setVegetation] = useState<VegetationCondition | ''>('');
  const [temperoReason, setTemperoReason] = useState('');
  const [weatherReason, setWeatherReason] = useState('');
  const [vegReason, setVegReason] = useState('');

  const [busy, setBusy] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [lastResult, setLastResult] = useState<MissionDispatchOut | null>(null);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    roboticsApi
      .issuerKeys()
      .then((res) => {
        if (!alive) return;
        setIssuerReady(Boolean(res?.keys && Object.keys(res.keys).length > 0));
      })
      .catch(() => {
        if (alive) setIssuerReady(false);
      });
    return () => {
      alive = false;
    };
  }, []);

  const refreshOps = async () => {
    setLoadingOps(true);
    setError(null);
    try {
      const res = await roboticsApi.listOperations(50);
      const routable = res.operations.filter(
        (o) => o.has_route && !DONE_STATUSES.has((o.status ?? '').toLowerCase()),
      );
      setOps(routable);
      if (operationId && !routable.some((o) => o.id === operationId)) {
        setOperationId('');
      }
    } catch {
      setError(t('dispatch.loadError'));
    } finally {
      setLoadingOps(false);
    }
  };

  useEffect(() => {
    if (issuerReady) {
      void refreshOps();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [uuid, issuerReady]);

  if (!issuerReady) {
    return null;
  }

  const needsTemperoOverride = tempero === 'NOT_OK';
  const needsWeatherOverride = weather !== '' && BAD_WEATHER.has(weather);
  const needsVegOverride = vegetation === 'TALL';

  const formReady =
    operationId !== '' &&
    labour !== '' &&
    implement !== '' &&
    tempero !== '' &&
    weather !== '' &&
    vegetation !== '' &&
    (!needsTemperoOverride || temperoReason.trim().length > 0) &&
    (!needsWeatherOverride || weatherReason.trim().length > 0) &&
    (!needsVegOverride || vegReason.trim().length > 0);

  const handleDispatch = async () => {
    if (!formReady) return;
    setBusy(true);
    setError(null);
    setFeedback(null);
    try {
      const speedNum = Math.min(2.0, Math.max(0.1, Number(maxSpeed) || 0.8));
      const winSec = Math.min(8 * 3600, Math.max(60, (Number(windowMin) || 60) * 60));
      const overrides: Record<string, { reason: string }> = {};
      if (needsTemperoOverride) overrides.tempero = { reason: temperoReason.trim() };
      if (needsWeatherOverride) overrides.weather = { reason: weatherReason.trim() };
      if (needsVegOverride) overrides.tall_vegetation = { reason: vegReason.trim() };

      const out = await roboticsApi.dispatchMission(uuid, {
        operation_id: operationId,
        labour,
        implement,
        on_authority_loss: policy,
        max_speed: speedNum,
        window_seconds: winSec,
        requires_local_engage: requiresLocalEngage,
        ...(Object.keys(overrides).length > 0 ? { overrides } : {}),
        conditions: {
          tempero,
          weather,
          vegetation,
          source: 'operator_confirmed',
        },
      });
      setLastResult(out);
      setFeedback(
        out.robot_connected
          ? t('dispatch.sentOnline', { id: out.mission_id, n: out.waypoint_count })
          : t('dispatch.sentOffline', { id: out.mission_id }),
      );
    } catch (e: unknown) {
      if (e instanceof ApiError && e.status === 503) {
        setError(e.detail || t('dispatch.unavailable'));
      } else if (e instanceof ApiError) {
        setError(e.detail || t('dispatch.failed'));
      } else {
        setError(t('dispatch.failed'));
      }
    } finally {
      setBusy(false);
    }
  };

  const handleCancel = async () => {
    setCancelling(true);
    setError(null);
    setFeedback(null);
    try {
      const res = await roboticsApi.cancelMission(uuid);
      if (cancelView(res) === 'delivered') {
        setFeedback(t('dispatch.cancelSent'));
      } else {
        setError(t('dispatch.cancelNotReceived'));
      }
    } catch {
      setError(t('dispatch.cancelFailed'));
    } finally {
      setCancelling(false);
    }
  };

  return (
    <Card padding="md">
      <Stack gap="inline">
        <Inline justify="between" align="center" wrap>
          <span className="text-nkz-sm font-semibold text-nkz-text-primary">{t('dispatch.title')}</span>
          <Button
            variant="ghost"
            size="sm"
            loading={loadingOps}
            onClick={() => void refreshOps()}
            leadingIcon={<RefreshCw size={14} />}
          >
            {t('dispatch.refresh')}
          </Button>
        </Inline>

        {ops.length === 0 ? (
          <Stack gap="tight">
            <span className="text-nkz-xs text-nkz-text-secondary">{t('dispatch.noOperations')}</span>
            <Inline gap="inline" align="center" wrap>
              <Button
                variant="secondary"
                size="sm"
                loading={cancelling}
                disabled={cancelling}
                onClick={() => void handleCancel()}
                leadingIcon={<XCircle size={14} />}
              >
                {t('dispatch.cancel')}
              </Button>
            </Inline>
          </Stack>
        ) : (
          <Stack gap="tight">
            <label className="text-nkz-xs text-nkz-text-secondary">
              {t('dispatch.operation')}
              <select
                className="w-full rounded-lg border border-nkz-border bg-nkz-surface px-2 py-1 text-nkz-xs text-nkz-text-primary"
                value={operationId}
                onChange={(e) => setOperationId(e.target.value)}
              >
                <option value="">{t('dispatch.selectRequired')}</option>
                {ops.map((o) => (
                  <option key={o.id} value={o.id}>
                    {o.operation_type ? `${o.operation_type} · ` : ''}
                    {o.id.split(':').slice(-1)[0]}
                  </option>
                ))}
              </select>
            </label>

            <div className="grid grid-cols-2 gap-2">
              <label className="text-nkz-xs text-nkz-text-secondary">
                {t('dispatch.labour')}
                <select
                  className="w-full rounded-lg border border-nkz-border bg-nkz-surface px-2 py-1 text-nkz-xs text-nkz-text-primary"
                  value={labour}
                  onChange={(e) => setLabour(e.target.value as MissionLabour | '')}
                >
                  <option value="">{t('dispatch.selectRequired')}</option>
                  {LABOURS.map((item) => (
                    <option key={item} value={item}>
                      {item}
                    </option>
                  ))}
                </select>
              </label>
              <label className="text-nkz-xs text-nkz-text-secondary">
                {t('dispatch.implement')}
                <select
                  className="w-full rounded-lg border border-nkz-border bg-nkz-surface px-2 py-1 text-nkz-xs text-nkz-text-primary"
                  value={implement}
                  onChange={(e) => setImplement(e.target.value as MissionImplement | '')}
                >
                  <option value="">{t('dispatch.selectRequired')}</option>
                  {IMPLEMENTS.map((item) => (
                    <option key={item} value={item}>
                      {item}
                    </option>
                  ))}
                </select>
              </label>
            </div>

            <div className="grid grid-cols-2 gap-2">
              <label className="text-nkz-xs text-nkz-text-secondary">
                {t('dispatch.maxSpeed')}
                <input
                  className="w-full rounded-lg border border-nkz-border bg-nkz-surface px-2 py-1 text-nkz-xs text-nkz-text-primary"
                  type="number"
                  step="0.1"
                  min="0.1"
                  max="2.0"
                  value={maxSpeed}
                  onChange={(e) => setMaxSpeed(e.target.value)}
                />
              </label>
              <label className="text-nkz-xs text-nkz-text-secondary">
                {t('dispatch.windowMin')}
                <input
                  className="w-full rounded-lg border border-nkz-border bg-nkz-surface px-2 py-1 text-nkz-xs text-nkz-text-primary"
                  type="number"
                  step="15"
                  min="5"
                  max="480"
                  value={windowMin}
                  onChange={(e) => setWindowMin(e.target.value)}
                />
              </label>
            </div>

            <label className="text-nkz-xs text-nkz-text-secondary">
              {t('dispatch.policy')}
              <select
                className="w-full rounded-lg border border-nkz-border bg-nkz-surface px-2 py-1 text-nkz-xs text-nkz-text-primary"
                value={policy}
                onChange={(e) => setPolicy(e.target.value as AuthorityLossPolicy)}
              >
                {POLICIES.map((p) => (
                  <option key={p} value={p}>
                    {p}
                  </option>
                ))}
              </select>
            </label>

            <span className="text-nkz-xs font-semibold text-nkz-text-primary">
              {t('dispatch.conditionsTitle')}
            </span>

            <div className="grid grid-cols-3 gap-2">
              <label className="text-nkz-xs text-nkz-text-secondary">
                {t('dispatch.tempero')}
                <select
                  className="w-full rounded-lg border border-nkz-border bg-nkz-surface px-2 py-1 text-nkz-xs text-nkz-text-primary"
                  value={tempero}
                  onChange={(e) => setTempero(e.target.value as TemperoCondition | '')}
                >
                  <option value="">{t('dispatch.selectRequired')}</option>
                  {TEMPERO_VALUES.map((v) => (
                    <option key={v} value={v}>
                      {v}
                    </option>
                  ))}
                </select>
              </label>
              <label className="text-nkz-xs text-nkz-text-secondary">
                {t('dispatch.weather')}
                <select
                  className="w-full rounded-lg border border-nkz-border bg-nkz-surface px-2 py-1 text-nkz-xs text-nkz-text-primary"
                  value={weather}
                  onChange={(e) => setWeather(e.target.value as WeatherCondition | '')}
                >
                  <option value="">{t('dispatch.selectRequired')}</option>
                  {WEATHER_VALUES.map((v) => (
                    <option key={v} value={v}>
                      {v}
                    </option>
                  ))}
                </select>
              </label>
              <label className="text-nkz-xs text-nkz-text-secondary">
                {t('dispatch.vegetation')}
                <select
                  className="w-full rounded-lg border border-nkz-border bg-nkz-surface px-2 py-1 text-nkz-xs text-nkz-text-primary"
                  value={vegetation}
                  onChange={(e) => setVegetation(e.target.value as VegetationCondition | '')}
                >
                  <option value="">{t('dispatch.selectRequired')}</option>
                  {VEGETATION_VALUES.map((v) => (
                    <option key={v} value={v}>
                      {v}
                    </option>
                  ))}
                </select>
              </label>
            </div>

            {needsTemperoOverride && (
              <label className="text-nkz-xs text-nkz-danger">
                {t('dispatch.overrideReason', { gate: 'tempero' })}
                <input
                  className="w-full rounded-lg border border-nkz-border bg-nkz-surface px-2 py-1 text-nkz-xs text-nkz-text-primary"
                  type="text"
                  value={temperoReason}
                  onChange={(e) => setTemperoReason(e.target.value)}
                  placeholder={t('dispatch.overridePlaceholder')}
                />
              </label>
            )}
            {needsWeatherOverride && (
              <label className="text-nkz-xs text-nkz-danger">
                {t('dispatch.overrideReason', { gate: 'weather' })}
                <input
                  className="w-full rounded-lg border border-nkz-border bg-nkz-surface px-2 py-1 text-nkz-xs text-nkz-text-primary"
                  type="text"
                  value={weatherReason}
                  onChange={(e) => setWeatherReason(e.target.value)}
                  placeholder={t('dispatch.overridePlaceholder')}
                />
              </label>
            )}
            {needsVegOverride && (
              <label className="text-nkz-xs text-nkz-danger">
                {t('dispatch.overrideReason', { gate: 'tall_vegetation' })}
                <input
                  className="w-full rounded-lg border border-nkz-border bg-nkz-surface px-2 py-1 text-nkz-xs text-nkz-text-primary"
                  type="text"
                  value={vegReason}
                  onChange={(e) => setVegReason(e.target.value)}
                  placeholder={t('dispatch.overridePlaceholder')}
                />
              </label>
            )}

            <label className="flex items-center gap-2 text-nkz-xs text-nkz-text-primary">
              <input
                type="checkbox"
                checked={requiresLocalEngage}
                onChange={(e) => setRequiresLocalEngage(e.target.checked)}
              />
              <span>{t('dispatch.requireLocalEngage')}</span>
            </label>

            {!formReady && (
              <span className="text-nkz-xs text-nkz-text-secondary">{t('dispatch.confirmConditionsHint')}</span>
            )}

            <Inline gap="inline" align="center" wrap>
              <Button
                variant="primary"
                size="sm"
                loading={busy}
                disabled={busy || !formReady || linkUp === false}
                onClick={() => void handleDispatch()}
                leadingIcon={<Send size={14} />}
              >
                {t('dispatch.send')}
              </Button>
              <Button
                variant="secondary"
                size="sm"
                loading={cancelling}
                disabled={cancelling}
                onClick={() => void handleCancel()}
                leadingIcon={<XCircle size={14} />}
              >
                {t('dispatch.cancel')}
              </Button>
            </Inline>
          </Stack>
        )}

        {lastResult && (
          <Inline gap="inline" align="center" wrap>
            <Badge intent={lastResult.robot_connected ? 'positive' : 'warning'}>
              {lastResult.mission_id}
            </Badge>
            <span className="text-nkz-xs text-nkz-text-secondary">
              {t('dispatch.summary', { wp: lastResult.waypoint_count, ko: lastResult.keepout_count })}
            </span>
          </Inline>
        )}
        {feedback && <span className="text-nkz-xs text-nkz-text-primary">{feedback}</span>}
        {error && <span className="text-nkz-xs text-nkz-danger">{error}</span>}
      </Stack>
    </Card>
  );
};
