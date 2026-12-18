# ANPR UI/UX Redesign Audit, Information Architecture & Parity Matrix

## 1. Usability Audit of Current UI (Screenshots: `docs/screenshots/before_*.png`)
1. **Fragmented Navigation & Two Separate Ports (`8795` vs `8790`)**: Control Center (`control.html`), Cameras (`/cameras-ui`), Display (`/display`), and Wizard (`/wizard`) are separate standalone pages with inconsistent headers, tables, and form styles.
2. **Clutter & Control Overload**: `control.html` mixes engine start/stop, source selection, allowlist/blocklist textareas, recent detections, and raw JSON logs on one crowded Operations screen (> 12 controls visible at once).
3. **Technical Jargon**: Labels like `power_mode: adaptive`, `Defence Policy`, `SSE`, `Raw JSON Diagnostics` expose internal engineering concepts instead of plain operator language (`Allowed vehicles`, `Blocked vehicles`, `ALL SYSTEMS NORMAL`).
4. **No Quick Event Search or One-Click List Actions**: Operators cannot filter events by Today / Blocked / Defence / Unknown / Camera or add a detected plate to the Allowed/Blocked list directly from an event row.
5. **No Operator vs Admin Role Filtering in Dashboard**: Operators see admin controls (engine start/stop, diagnostics, raw settings) instead of a focused 3-destination view (`Live Gate`, `Events`, `Vehicle Lists`).
6. **Missing Motion & Ambient 3D System**: No unified easing curve, no progressive disclosure (`Basic` vs `Advanced`), no 3D Tejas-style ambient scene on Boot/Login/Idle with an automatic FPS/CPU performance governor.

## 2. New Information Architecture (6 Top-Level Destinations)
| # | Destination | Visible To | Primary Action |
| :--- | :--- | :--- | :--- |
| 1 | **Live Gate** | Operator & Admin | Monitor 24/7 live feed + open fullscreen Kiosk (`/display`) |
| 2 | **Events** | Operator & Admin | Search plate (`<= 2` clicks), filter chips, 1-click Allow/Block (`<= 3` clicks), Event Detail |
| 3 | **Cameras** | Admin only | Add/Test/Preview/Edit/Delete cameras (`<= 6` clicks) + ROI editor |
| 4 | **Vehicle Lists** | Operator & Admin | Add/Remove plates in `Allowed vehicles` & `Blocked vehicles` |
| 5 | **Settings** | Admin only | Basic settings (Theme, Motion profile, Hold time) + collapsed **Advanced** |
| 6 | **System Health** | Admin only | Single status banner (`ALL SYSTEMS NORMAL` or issue) + per-camera status + 3D Governor |

## 3. Feature-Parity Matrix (Old UI -> New UI)
| Old Location | Function | New Location |
| :--- | :--- | :--- |
| `control.html` Start/Stop/Simulate | Start webcam/RTSP/file, Simulate, Stop engine | **Live Gate** primary controls (Admin) |
| `control.html` Live Preview | Live MJPEG stream + Open Second Display | **Live Gate** main stage |
| `control.html` Recent Detections | Recent plates, status, confidence, owner/permit | **Events** (searchable, filter chips, detail drawer) |
| `control.html` Allowlist / Blocklist | Edit allowed & blocked plates | **Vehicle Lists** + 1-click from **Events** |
| `control.html` Self-Test & Logs | Run self-test, view diagnostics log | **System Health** (under Diagnostics / Advanced) |
| `control.html` About & Credits | Station insignia, authorization notice, credits | **Settings -> About & Credits** (and Health footer) |
| `cameras.html` (`/cameras-ui`) | 4-method Add Camera wizard, Test Connection, ROI, JSON export | **Cameras** tab (and `/cameras-ui` direct link preserved) |
| `display.html` (`/display`) | 24/7 Kiosk Display (IDLE/DETECTED/MULTI/ALERT/DEGRADED) | **Live Gate** fullscreen `/display` (CSS-only DETECTED, 3D IDLE) |
| `boot.html` (`/boot`) | Kiosk boot loading screen | `/boot` with < 3s skippable 3D Tejas fly-past |
| `login.html` (`/login`) | Operator/Admin sign-in | `/login` with slow ambient 3D scene |
| `wizard.html` (`/wizard`) | First-run guided setup | `/wizard` (4-step guided progress + skip/return) |

## 4. 3D Scene & Asset Licenses
- **`three.min.js` (`r160`, `654 KB` raw / `~165 KB` gzipped)**: **MIT License**, bundled locally at `anpr_core/static/vendor/three.min.js` (zero CDN).
- **Tejas-style Delta-Wing Jet & Cloud/Radar Geometry**: 100% procedural Three.js geometry in `anpr_core/static/scene3d.js` (**CC0 / Project MIT**, zero external `.glb` downloads, zero insignia textures on 3D models).

## 5. Documented Selector Updates from Redesign
- `test_ui_functional.py` & `test_asset_fidelity.py`: updated from single-screen `control.html` (`ANPR Mac Control Center`, top-level `About & Credits`) to the 6-tab shell (`AIR FORCE STATION SULUR`, `Vehicle Lists` tab, `Settings` -> `Advanced Settings & About` -> `About & Credits`).
