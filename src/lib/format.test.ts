import { describe, expect, it } from 'vitest';
import panelSource from '../components/cockpit/MissionDispatchPanel.tsx?raw';
import { cancelView, estopView, formatSpeedPair, heartbeatKey, linkKey, modeIntent, num, robotConfig } from './format';

describe('heartbeatKey', () => {
  it('distinguishes never seen, online and stale', () => {
    expect(heartbeatKey(null)).toEqual({ key: 'live.never' });
    expect(heartbeatKey({ online: true, heartbeat_age_s: 0.8 } as never)).toEqual({ key: 'live.online' });
    expect(heartbeatKey({ online: false, heartbeat_age_s: 75 } as never)).toEqual({ key: 'live.staleFor', n: 75 });
  });
});

describe('estopView', () => {
  const sent = { published: true, robot_connected: true, sent_at: 100 };
  const live = (mode: string | null, mode_at: number | null, online = true) =>
    ({ online, heartbeat_age_s: 0.5, vitals_age_ms: 1, mode, mode_at, telemetry: null }) as never;

  it('only confirms when the online robot reports ESTOP after the stop was sent', () => {
    expect(estopView(null, null)).toBe('idle');
    expect(estopView({ ...sent, robot_connected: false }, live('AUTO', 90))).toBe('sentNoRobot');
    expect(estopView(sent, live('AUTO', 90))).toBe('sentUnconfirmed');
    expect(estopView(sent, live('ESTOP', 101))).toBe('confirmed');
  });

  it('does not confirm from a stale or offline ESTOP', () => {
    expect(estopView(sent, live('ESTOP', 50))).toBe('sentUnconfirmed');              // reported before this stop
    expect(estopView({ ...sent, robot_connected: false }, live('ESTOP', 101, false))).toBe('sentNoRobot');
    expect(estopView(sent, null)).toBe('sentUnconfirmed');
  });
});

describe('linkKey', () => {
  it('does not show an unknown link as up', () => {
    expect(linkKey(true)).toBe('live.linkUp');
    expect(linkKey(false)).toBe('live.linkDown');
    expect(linkKey(null)).toBe('live.linkUnknown');
  });
});

describe('num', () => {
  it('formats numbers and shows a dash for missing or malformed telemetry', () => {
    expect(num(12.345, 1)).toBe('12.3');
    expect(num(undefined, 1)).toBe('—');
    expect(num('7' as never, 0)).toBe('—');
    expect(num(Number.NaN, 0)).toBe('—');
  });
});

describe('robotConfig', () => {
  it('produces the settings the robot bridge needs, without the password', () => {
    const text = robotConfig({ endpoint: 'tcp/192.0.2.10:7447', username: 'u1', password: 'secret', key_prefix: 'nkz/acme/u1' });
    expect(text).toContain('tcp/192.0.2.10:7447');
    expect(text).toContain('nkz/acme/u1');
    expect(text).not.toContain('secret');
  });
});

describe('formatSpeedPair', () => {
  it('computes km/h instantaneously from SI lin_x and falls back to speed_kmh', () => {
    expect(formatSpeedPair({ lin_x: 1.0, speed_kmh: 99.0 })).toEqual({ kmh: '3.6', mps: '1.00' });
    expect(formatSpeedPair({ lin_x: -0.5 })).toEqual({ kmh: '1.8', mps: '0.50' });
    expect(formatSpeedPair({ speed_kmh: 7.2 })).toEqual({ kmh: '7.2', mps: '2.00' });
    expect(formatSpeedPair(null)).toEqual({ kmh: '—', mps: '—' });
  });
});

describe('modeIntent', () => {
  it('maps every canonical mode including RECOVERY to its semantic intent', () => {
    expect(modeIntent('ESTOP')).toBe('negative');
    expect(modeIntent('RECOVERY')).toBe('warning');
    expect(modeIntent('MANUAL')).toBe('positive');
    expect(modeIntent('AUTO')).toBe('info');
    expect(modeIntent('MISSION')).toBe('info');
    expect(modeIntent(null)).toBe('default');
  });
});

describe('blocker 4: cancelView & MissionDispatchPanel cancel semantics', () => {
  it('distinguishes delivered from notReceived when robot_connected is false', () => {
    expect(cancelView(null)).toBe('idle');
    expect(cancelView({ published: true, robot_connected: false, sent_at: 100 })).toBe('notReceived');
    expect(cancelView({ published: false, robot_connected: true, sent_at: 100 })).toBe('notReceived');
    expect(cancelView({ published: true, robot_connected: true, sent_at: 100 })).toBe('delivered');
  });

  it('never disables Cancel on linkUp === false and inspects robot_connected on cancel response', () => {
    expect(panelSource).not.toMatch(/disabled=\{cancelling \|\| linkUp === false\}/);
    expect(panelSource).toMatch(/cancelView\(res\)/);
    expect(panelSource).toMatch(/cancelNotReceived/);
  });
});
