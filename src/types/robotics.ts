/** Wire types of the robotics API (/api/robotics). Mirror backend/app/api/*.py. */

export type EnrollmentState = 'applying' | 'active' | 'failed' | 'pending_acl';
export type RobotMode = 'MANUAL' | 'AUTO' | 'MISSION' | 'RECOVERY' | 'ESTOP';

/** Robot telemetry as published by the robot (robot bridge spec, "RobotTelemetry"). */
export interface RobotTelemetry {
  battery_pct: number;
  heading_deg: number;
  lat: number;
  lon: number;
  lin_x: number;
  ang_z: number;
  speed_kmh: number;
  ts: number;
  battery_source?: string;
  bms_voltage_v?: number;
}

export interface AsAppliedZoneSummary {
  distance_m: number;
  area_m2: number;
  mean_vra_pct: number;
}

export interface AsAppliedSummary {
  mission_id?: string | null;
  implement_id?: string | null;
  total_distance_m?: number;
  total_area_m2?: number;
  mean_vra_pct?: number;
  active_seconds?: number;
  zones?: Record<string, AsAppliedZoneSummary>;
}

export interface RobotMissionStatus {
  ts: number;
  service_state?: string | null;
  mission?: Record<string, unknown> | null;
  last_error?: string;
  operation_id?: string | null;
  parcel_id?: string | null;
  implement_id?: string | null;
  work_fsm?: string | null;
  desired_phase?: string | null;
  hitch_pos_pct?: number | null;
  vra_rate_pct?: number | null;
  as_applied?: AsAppliedSummary | null;
}

export interface LiveState {
  online: boolean;
  heartbeat_age_s: number | null;
  vitals_age_ms: number | null;
  mode: RobotMode | null;
  mode_at: number | null;
  telemetry: Partial<RobotTelemetry> | null;
  mission_status?: RobotMissionStatus | null;
  mission_status_at?: number | null;
}

export interface FleetRobot {
  device_uuid: string;
  name: string;
  enrollment: { state: EnrollmentState } | null;
  live: LiveState | null;
}

export interface FleetOut {
  robots: FleetRobot[];
  link_up: boolean;
}

export interface ZenohCredential {
  endpoint: string;
  username: string;
  password: string;
  key_prefix: string;
}

export interface EnrollOut {
  device_uuid: string;
  state: EnrollmentState;
  zenoh: ZenohCredential;
  issuer_keys?: Record<string, string> | null;
}

export interface PlannedOperationSummary {
  id: string;
  operation_type?: string | null;
  status?: string | null;
  parcel_id?: string | null;
  planned_start?: string | null;
  has_route: boolean;
}

export interface PlannedOperationsOut {
  operations: PlannedOperationSummary[];
}

export type MissionLabour = 'transit' | 'mow' | 'seed' | 'roll' | 'spray_row';
export type MissionImplement = 'none' | 'mower' | 'seeder' | 'roller' | 'mister';
export type AuthorityLossPolicy = 'stop_and_hold' | 'disengage_stop_hold' | 'finish_pass_then_stop';

export type TemperoCondition = 'OK' | 'NOT_OK';
export type WeatherCondition = 'CLEAR' | 'CLOUDY' | 'WINDY' | 'RAIN' | 'FOG' | 'SNOW';
export type VegetationCondition = 'SHORT' | 'MEDIUM' | 'TALL';
export type ConditionSource = 'operator_confirmed' | 'telemetry';

export interface MissionConditionsIn {
  tempero: TemperoCondition;
  weather: WeatherCondition;
  vegetation: VegetationCondition;
  source: ConditionSource;
}

export interface MissionDispatchIn {
  operation_id: string;
  labour?: MissionLabour;
  implement: MissionImplement;
  on_authority_loss: AuthorityLossPolicy;
  max_speed: number;
  window_seconds: number;
  requires_local_engage: boolean;
  overrides?: Record<string, { reason: string }>;
  conditions: MissionConditionsIn;
}

export interface MissionDispatchOut {
  grant_id: string;
  mission_id: string;
  operation_id: string;
  waypoint_count: number;
  keepout_count: number;
  published: boolean;
  robot_connected: boolean;
  sent_at: number;
}

export interface MissionCancelOut {
  published: boolean;
  robot_connected: boolean;
  sent_at: number;
}

export interface EstopOut {
  published: boolean;
  robot_connected: boolean;
  sent_at: number;
}

export interface EstopAllOut {
  results: (EstopOut & { device_uuid: string })[];
  failed: string[];
}
