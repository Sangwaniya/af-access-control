# ANPR UI Revamp Audit, Information Architecture & Parity Matrix (React 18 + TS)

## 1. Audit of Existing UI (`anpr_core/static/*.html`)
1. **Six+ fragmented static HTML pages**: Separate `app.html`, `display.html`, `cameras.html`, `control.html`, `boot.html`, `login.html`, and `wizard.html` with duplicated DOM/fetch logic and no shared TypeScript API client or schema validation.
2. **Engine tuning & local lists mixed into main UI**: Local allowlist/blocklist (`Vehicle Lists` tab), `power_mode`, and ROI/lane editing sit in primary views instead of treating the Station Registry API (`127.0.0.1:8003/api/v1/vehicles/<PLATE>`) as the source of truth.
3. **No defensive Detection Card state machine**: Concurrent detections, out-of-order registry responses, API timeouts/5xx/401, and SSE disconnects lack `AbortController`, request-ID ordering, circuit breaker, or explicit `DETECTED -> CHECKING -> VERDICT -> HOLD -> IDLE` transitions.
4. **Raw system enums & jargon**: Raw strings like `FOUR_WHEELER` or `SENTRY HALT` appear without sentence-case formatting (`Four-wheeler`).

## 2. New Information Architecture (5 Navigation Items Only)
| # | Nav Item | Route | Primary Purpose | Role Visibility |
| :--- | :--- | :--- | :--- | :--- |
| 1 | **Gate** | `#/gate` | 24/7 Live Feed + Detection Card (`ALLOWED` / `DENIED` / `REVIEW` / `UNKNOWN` / `ERROR`) + `Confirm` / `Fix plate` / `Wrong read` | Operator, Supervisor, Admin |
| 2 | **History** | `#/history` | Searchable log, filter chips (`Today`, `Allowed`, `Denied`, `Review`, `Defence`), date range, detail drawer, CSV export, virtualized list | Operator, Supervisor, Admin |
| 3 | **Cameras** | `#/cameras` | Camera cards + live thumbnail, Add Camera (RTSP / Brand Preset / Webcam), step-by-step Test Connection with fix hints | Admin |
| 4 | **Settings** | `#/settings` | **Basic** (station/gate names, registry URL + Test, detail level, sounds, language, motion) + collapsed **Advanced** (Ignore areas, local override lists, engine tuning) | Supervisor / Admin |
| 5 | **System** | `#/system` | Single status banner (`All systems normal` or issue) + tiles for Engine, Cameras, Registry API (latency/breaker), Storage, Clock sync, Audit log | Admin |

## 3. Feature-Parity Matrix (Old UI -> New React UI)
| Old Location | Function | New Location |
| :--- | :--- | :--- |
| `app.html` Live Gate / `display.html` | 24/7 live camera feed, fullscreen kiosk, plate card, defence policy | **Gate** (`#/gate`) |
| `app.html` Events & Lookup | Event log, plate search, registry lookup, event detail | **History** (`#/history`) + **Gate** live card |
| `app.html` Vehicle Lists | Manual allowed/blocked plate overrides | **Settings > Advanced > Local override lists** |
| `cameras.html` ROI editor | Draw ROI / ignore regions on live preview | **Settings > Advanced > Ignore areas** (optional) |
| `cameras.html` Add/Test/Delete | RTSP/Preset/ONVIF/USB add, Test Connection, enable/disable/delete | **Cameras** (`#/cameras`) |
| `app.html` Settings & About | Theme, motion, branding/insignia, credits, authorization notice | **Settings** (`#/settings`) |
| `app.html` System Health | Status banner, self-test, 3D governor, wizard link | **System** (`#/system`) + **First-run Wizard** (`#/wizard`) |

## 4. Derived Registry API Contract (`GET /api/v1/vehicles/:plate`)
Derived directly from the real `TN37DQ4318` response:
- Root: `plate_number_normalized`, `vehicle_pass_code`, `owner_full_name`, `owner_rank_or_title`, `owner_service_or_emp_no`, `owner_display_pass_code`, `vehicle_category`, `make_model`, `color`, `station_permit_no`, `permit_valid_from`, `permit_valid_until`, `status`, `is_blacklisted`, `blacklist_reason`, `presence_state`.
- `compliance_report`: `alert_tier` (`GREEN` | `AMBER` | `RED`), `primary_reason`, `sentry_halt_required`, `certificate_statuses[]` (`doc_kind`: `RC` | `DL` | `INSURANCE` | `PUC` | `STATION_PERMIT`, `expiry_date`, `days_remaining`, `is_exempt`, `tier`).
