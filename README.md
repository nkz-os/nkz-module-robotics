# Robotics & Fleet Module (`nkz-module-robotics`)

**Standard**: NKZ (Nekazari) · FIWARE NGSI-LD Smart Data Models  
**License**: AGPL-3.0-only

Multi-tenant robotics fleet supervision, assert-only E-Stop, and Ed25519-signed mission dispatch for Nekazari Platform.

---

## Architecture

- **Device identity & VPN (`nkz-module-vpn`):** each rover is claimed as an NGSI-LD `ManufacturingMachine` (`category="robot"`) and joins the Headscale tailnet with `--hostname=<device_uuid>`.
- **Control & Telemetry plane (Zenoh over VPN):** isolated per-robot ACLs under `nkz/{tenant}/{device_uuid}/*`:
  - **Uplink (robot → platform):** `telemetry`, `heartbeat`, `mode` (`MANUAL`/`AUTO`/`MISSION`/`RECOVERY`/`ESTOP`), `mission/status` (implement FSM, VRA rate, *as-applied* metrics).
  - **Downlink (platform → robot):**
    - `safety/estop` — strict assert-only `{"data": true}` (re-arming is always local on the robot).
    - `mission/grant`, `mission/submit`, `mission/cancel`, `conditions` — Ed25519-signed Plan 2 mission bundles translated from GIS-Routing `AgriParcelOperation` entities.
- **Route planning (`nkz-module-gis-routing`):** rovers (`category="robot"`) are planned with the same parcel/swath/exclusion/VRA workflow as conventional tractors, persisting `AgriParcelOperation` in Orion-LD. `nkz-module-robotics` signs and dispatches those operations and reconciles live twin state (`ManufacturingMachine`) and `AgriParcelOperation` closure in Orion-LD.

---

## Rover Onboarding (4 Steps)

1. **Register (`PlatformAdmin`):** Device Management → Register device (`device_type: "rover"`, lowercase RFC 4122 UUID) → obtain `claim_code`.
2. **Claim (`TenantAdmin`):** Device Management → Add device with `UUID + claim_code` → copy one-time Headscale `login_server` + `preauth_key`.
3. **Enroll (`TenantAdmin`):** Robotics → Enroll robot → copy one-time Zenoh `endpoint` + `password` and the platform's Ed25519 `issuer_keys` (also available at `GET /api/robotics/fleet/issuer-keys`). Wait until enrollment state is **Active**.
4. **Provision on the robot (Raspberry Pi 5):** write `/etc/nekazari/nkz-device.json` and run `provision_nekazari.sh --verify-zenoh` (see `basabot/deploy/pi/README.md` in `basabot-tartalo`).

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
- `MISSION_ISSUER_PRIVATE_KEY_HEX` (64-char hex Ed25519 seed, mounted from K8s Secret `robotics-module-secrets` key `mission-issuer-private-key`; when unset, mission dispatch returns HTTP `503` without affecting telemetry or E-Stop).
