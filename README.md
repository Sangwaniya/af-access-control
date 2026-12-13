# AFS Sulur — Trident Access Management Console

## IAF Editorial Theme Customization Guide

### 1. Swapping Theme Tokens
All colors, typography, borders, and easing curves are centralized as CSS variables in `apps/web_console/src/styles/station_theme.css`:
- `--iaf-navy`, `--iaf-navy-deep`, `--iaf-navy-surface`, `--iaf-navy-elevated`
- `--iaf-blue`, `--iaf-steel`, `--iaf-offwhite`, `--iaf-saffron`, `--iaf-green`, `--iaf-gold`
- `--iaf-ease` (`cubic-bezier(0.22, 1, 0.36, 1)`)

Update those variables in `:root` and the `[data-theme="dark"]` / `[data-theme="light"]` blocks to restyle the entire console without touching component files.

### 2. Swapping Fonts (Air-Gapped Local Bundle)
Fonts are bundled locally via `@fontsource/*` in `apps/web_console/src/main.tsx` (no external Google Fonts CDN requests, preserving `scripts/sanitize-airgap.mjs` compliance):
- Headings: `@fontsource/barlow-condensed` (`--font-heading`)
- Body: `@fontsource/ibm-plex-sans` (`--font-sans`)
- HUD / Coordinates: `@fontsource/ibm-plex-mono` (`--font-mono`)
- Devanagari Motto: `@fontsource/noto-sans-devanagari` (`--font-devanagari`)

To swap a font, install the replacement `@fontsource/*` package, import it in `main.tsx`, and update the `--font-*` CSS variables in `station_theme.css`.

### 3. Swapping Images
Responsive WebP assets (`640w`, `1024w`, `1600w`) live under:
- `apps/web_console/public/images/tejas/`
- `apps/web_console/public/images/sulur/`

Replace the `.webp` files keeping the same filenames (or update `GALLERY_PHOTOS` in `apps/web_console/src/components/iaf/TejasHeritageStrip.tsx` and the hero `<img>` in `apps/web_console/src/pages/LoginScreen.tsx`) and update `IMAGE_MANIFEST.md` with license/author credits.

### 4. Swapping the 3D Tejas Model
The 3D hero jet is lazy-loaded in `apps/web_console/src/components/iaf/JetScene.tsx` -> `JetCanvasInner.tsx`.
- Currently it uses a procedural low-poly compound-delta-wing + single-fin Tejas mesh (`TejasModel`).
- To swap in a CC0 `.glb` model, place the `.glb` in `apps/web_console/public/models/tejas.glb` and replace `TejasModel` in `JetCanvasInner.tsx` with `useGLTF("/models/tejas.glb")` from `@react-three/drei`, keeping the `useFrame` flyby/tilt and `WebGlErrorBoundary` fallback intact.
