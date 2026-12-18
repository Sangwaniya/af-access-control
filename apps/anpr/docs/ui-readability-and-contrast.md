# White + IAF Theme Contrast & 5-Second Readability Check

## 1. WCAG Contrast Report (Light Default Palette)
| Element | Foreground | Background | Ratio | Target |
| :--- | :--- | :--- | :--- | :--- |
| Body text (`ink` on `white`) | `#0A1A33` | `#FFFFFF` | **17.4 : 1** | AAA (>= 7:1) |
| Muted labels (`muted ink` on `white`) | `#46577A` | `#FFFFFF` | **7.1 : 1** | AAA (>= 7:1) |
| Primary / Header (`Air Force blue` on `white`) | `#00308F` | `#FFFFFF` | **11.3 : 1** | AAA (>= 7:1) |
| Allowed banner (`white` on `#11743A`) | `#FFFFFF` | `#11743A` | **5.7 : 1** | AA Large+Normal |
| Denied banner (`white` on `#B42318`) | `#FFFFFF` | `#B42318` | **5.8 : 1** | AA Large+Normal |
| Needs review banner (`white` on `#8A5A00`) | `#FFFFFF` | `#8A5A00` | **5.9 : 1** | AA Large+Normal |
| Unknown banner (`white` on `#46577A`) | `#FFFFFF` | `#46577A` | **7.1 : 1** | AAA |
| Error banner (`white` on `#6B2D8A`) | `#FFFFFF` | `#6B2D8A` | **8.7 : 1** | AAA |

## 2. 5-Second Readability Check (From 2 m at Gate)
1. **ALLOWED (`react_light_gate_allowed_1080p.png`)**:
   - Verdict: Solid green banner `ALLOWED` + checkmark icon + `"All documents are valid"`
   - Plate: High-contrast `#0A1A33` on `#FFFFFF` bordered tile `TN37DQ4318`
   - Who: `Sqn Ldr Vikramaditya Menon`
   - What vehicle: `White Mahindra XUV700 (Four-wheeler)` + `Now: Inside the station` + `Next to expire: Pollution certificate (PUC)`
2. **DENIED (Expired permit)**: Solid crimson `#B42318` banner `DENIED` + X icon + `"Station permit expired on 30 Nov 2026"`
3. **NEEDS REVIEW**: Solid amber-brown `#8A5A00` banner `NEEDS REVIEW` + warning triangle + explicit `Confirm and let in` / `Fix plate` buttons
4. **ERROR / UNKNOWN**: Solid `#6B2D8A` / `#46577A` banner with plain next-step text — never shows `ALLOWED`.
