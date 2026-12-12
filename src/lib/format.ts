import type {
  EstopOut,
  LiveState,
  MissionCancelOut,
  RobotMode,
  RobotTelemetry,
  ZenohCredential,
} from '../types/robotics';

export type HeartbeatView = { key: 'live.never' } | { key: 'live.online' } | { key: 'live.staleFor'; n: number };

export function heartbeatKey(live: Pick<LiveState, 'online' | 'heartbeat_age_s'> | null): HeartbeatView {
  if (!live || live.heartbeat_age_s === null || live.heartbeat_age_s === undefined) return { key: 'live.never' };
  if (live.online) return { key: 'live.online' };
  return { key: 'live.staleFor', n: Math.round(live.heartbeat_age_s) };
}

export type EstopView = 'idle' | 'sentNoRobot' | 'sentUnconfirmed' | 'confirmed';
export type CancelView = 'idle' | 'delivered' | 'notReceived';

/** Cancel uses Zenoh without retention: only delivered if the robot was matched on the router. */
export function cancelView(result: MissionCancelOut | null): CancelView {
  if (!result) return 'idle';
  return result.published && result.robot_connected ? 'delivered' : 'notReceived';
}

/**
 * An E-Stop counts as done only when the robot, online, reports ESTOP after this
 * stop was sent (both times are the server's clock). An older ESTOP proves nothing.
 */
export function estopView(result: EstopOut | null, live: LiveState | null): EstopView {
  if (!result) return 'idle';
  if (live?.online && live.mode === 'ESTOP' && live.mode_at !== null && live.mode_at >= result.sent_at) {
    return 'confirmed';
  }
  return result.robot_connected ? 'sentUnconfirmed' : 'sentNoRobot';
}

/** Platform link label; unknown (stream not open yet) is never shown as up. */
export function linkKey(linkUp: boolean | null): 'live.linkUp' | 'live.linkDown' | 'live.linkUnknown' {
  if (linkUp === null) return 'live.linkUnknown';
  return linkUp ? 'live.linkUp' : 'live.linkDown';
}

/** Semantic badge intent for the 5 canonical robot modes (aligned with basabot_cockpit). */
export function modeIntent(mode: RobotMode | null | undefined): 'default' | 'positive' | 'warning' | 'negative' | 'info' {
  switch (mode) {
    case 'ESTOP':
      return 'negative';
    case 'RECOVERY':
      return 'warning';
    case 'MANUAL':
      return 'positive';
    case 'AUTO':
    case 'MISSION':
      return 'info';
    default:
      return 'default';
  }
}

/** Telemetry comes from the robot as-is: a missing or malformed value shows a dash, never a crash. */
export function num(value: unknown, digits: number): string {
  return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) : '—';
}

/**
 * Compute instantaneous speed readout from SI m/s (`lin_x`), falling back to `speed_kmh`.
 * Platform data layer stays in SI m/s (MTS); UI displays field-friendly km/h + (m/s).
 */
export function formatSpeedPair(tel: Partial<RobotTelemetry> | null | undefined): { kmh: string; mps: string } {
  if (!tel) return { kmh: '—', mps: '—' };
  const linX = typeof tel.lin_x === 'number' && Number.isFinite(tel.lin_x) ? Math.abs(tel.lin_x) : null;
  const kmhRaw = typeof tel.speed_kmh === 'number' && Number.isFinite(tel.speed_kmh) ? Math.abs(tel.speed_kmh) : null;
  const mps = linX !== null ? linX : kmhRaw !== null ? kmhRaw / 3.6 : null;
  if (mps === null) return { kmh: '—', mps: '—' };
  return { kmh: (mps * 3.6).toFixed(1), mps: mps.toFixed(2) };
}

/** Settings for the robot's cloud bridge (the password is shown separately, once). */
export function robotConfig(c: ZenohCredential): string {
  return [
    `zenoh_endpoint: ${c.endpoint}`,
    `zenoh_username: ${c.username}`,
    `key_prefix: ${c.key_prefix}`,
    'zenoh_password: <stored in the credentials file, never in robot_config.json>',
  ].join('\n');
}
