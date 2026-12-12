# Robotics & Fleet Module (`nkz-module-robotics`)

**Standard**: NKZ (Nekazari) · FIWARE NGSI-LD Smart Data Models  
**License**: AGPL-3.0

Multi-tenant robotics fleet supervision, assert-only E-Stop, and Ed25519-signed mission dispatch for Nekazari Platform.

---

## Architecture

- **Device identity & VPN (`nkz-module-vpn`):** each robot is claimed as an NGSI-LD `ManufacturingMachine` (`category="robot"`) and joins the platform VPN with `--hostname=<device_uuid>`.
- **Control & Telemetry plane (Zenoh over VPN):** isolated per-robot ACLs under `nkz/{tenant}/{device_uuid}/*`:
  - **Uplink (robot → platform):** `telemetry`, `heartbeat`, `mode` (`MANUAL`/`AUTO`/`MISSION`/`RECOVERY`/`ESTOP`), `mission/status` (implement FSM, VRA rate, *as-applied* metrics).
  - **Downlink (platform → robot):**
    - `safety/estop` — strict assert-only `{"data": true}` (re-arming is always local on the robot).
    - `mission/grant`, `mission/submit`, `mission/cancel`, `conditions` — Ed25519-signed mission bundles translated from GIS-Routing `AgriParcelOperation` entities.
- **Route planning (`nkz-module-gis-routing`):** robots (`category="robot"`) are planned with the same parcel/swath/exclusion/VRA workflow as conventional tractors, persisting `AgriParcelOperation` in Orion-LD. `nkz-module-robotics` signs and dispatches those operations and reconciles live twin state (`ManufacturingMachine`) and `AgriParcelOperation` closure in Orion-LD.

---

## Robot Onboarding (4 Steps)

1. **Register (`PlatformAdmin`):** Device Management → Register device (`device_type: "rover"`, lowercase RFC 4122 UUID) → obtain `claim_code`.
2. **Claim (`TenantAdmin`):** Device Management → Add device with `UUID + claim_code` → copy one-time VPN credentials.
3. **Enroll (`TenantAdmin`):** Robotics → Enroll robot → copy one-time Zenoh `endpoint` + `password` and the platform's Ed25519 `issuer_keys` (also available at `GET /api/robotics/fleet/issuer-keys`). Wait until enrollment state is **Active**.
4. **Provision on the robot:** store the device bundle, Zenoh credentials (`0600`), and `issuer_keys.json` on the robot and verify the authenticated Zenoh link.

---

## Development

### Frontend
```bash
pnpm install
pnpm run typecheck
pnpm test
pnpm run check:host-classes
pnpm run build
```

### Backend
```bash
cd backend
ruff check app/ tests/
pytest
```

Optional environment variables for Ed25519 mission signing:
- `MISSION_ISSUER_KEY_ID` (default: `nkz-platform-v1`)
- `MISSION_ISSUER_PRIVATE_KEY_HEX` (64-char hex Ed25519 seed, mounted from K8s Secret `robotics-module-secrets` key `mission-issuer-private-key`; when unset, mission dispatch returns HTTP `503` and the dispatch panel stays hidden without affecting telemetry or E-Stop).
