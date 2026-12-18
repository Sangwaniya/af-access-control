# Assets & Font Licenses Manifest

## Official & Dev-Only Insignia Assets (`assets.lock.json`)
| Asset Key | Path | Status | Official | License / Source | Fallback Behavior |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `iaf_crest` | `branding/dev-only/iaf_crest.svg` | **Dev Stop-Gap** | `false` | GODL-India (Wikimedia Commons `File:Indian_Air_Force_Crest.svg`) | Neutral labelled placeholder (`IAF CREST`) |
| `iaf_roundel` | `branding/dev-only/iaf_roundel.svg` | **Dev Stop-Gap** | `false` | Public Domain (Wikimedia Commons `File:Roundel_of_India.svg`) | Neutral labelled placeholder (`IAF ROUNDEL`) |
| `iaf_ensign` | `branding/dev-only/iaf_ensign.svg` | **Dev Stop-Gap** | `false` | CC0 (Wikimedia Commons `File:Air_Force_Ensign_of_India.svg`) | Neutral labelled placeholder (`IAF ENSIGN`) |
| `iaf_wordmark` | _(missing)_ | **Missing** | `false` | `indianairforce.nic.in` fetch blocked/HTML | Neutral labelled placeholder (`IAF WORDMARK`) |
| `station_crest` | _(missing)_ | **Missing** | `false` | AFS Sulur crest not publicly available | Neutral labelled placeholder (`AFS SULUR CREST`) |

> **Authorization Notice:** Official IAF insignia and station crests must only be placed in `branding/official/` and displayed with authorization from the unit/PRO. When `branding.require_official: true` (production default), `anpr_ctl.py assets verify` and `make deb` fail if any `dev-only` (`official: false`) or unverified asset is referenced. Screens using `official: false` assets display a `DEV ASSET` corner tag.

## Bundled Offline Fonts (`anpr_core/static/fonts/`)
| Font File | Family | License | Source |
| :--- | :--- | :--- | :--- |
| `BarlowCondensed-Bold.ttf` | Barlow Condensed | SIL Open Font License 1.1 (OFL-1.1) | Google Fonts `ofl/barlowcondensed` |
| `IBMPlexSans-Regular.ttf` | IBM Plex Sans | SIL Open Font License 1.1 (OFL-1.1) | Google Fonts `ofl/ibmplexsans` |
| `IBMPlexMono-Regular.ttf` | IBM Plex Mono | SIL Open Font License 1.1 (OFL-1.1) | Google Fonts `ofl/ibmplexmono` |
| `IBMPlexMono-SemiBold.ttf` | IBM Plex Mono | SIL Open Font License 1.1 (OFL-1.1) | Google Fonts `ofl/ibmplexmono` |
| `NotoSansDevanagari-Bold.ttf` | Noto Sans Devanagari | SIL Open Font License 1.1 (OFL-1.1) | Google Fonts `ofl/notosansdevanagari` |
