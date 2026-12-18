# Master IAF UX-First Deliverables (AFS Sulur ANPR Gate Portal)

## 1. UX Audit & Sitemap
- **Issues Resolved:** Replaced dark navy header/canvas in daytime ops with 60-30-10 Cloud Alabaster (`#F8FAFC`) + Pure White (`#FFFFFF`) + IAF Midnight Navy (`#0A2240`) + Sky Blue (`#2B6CB0`) + Roundel Saffron (`#D97706`) CTAs; added sticky top navigation, wayfinding breadcrumbs, 4-card Quick-Action strip, and structured Midnight Navy footer.
- **Sitemap:** `Gate` (`#/gate`) | `History` (`#/history`) | `Cameras` (`#/cameras`) | `Settings` (`#/settings`) | `System` (`#/system`).

## 2. Design Tokens (`anpr_core/static/themes.css` & `ui/src/styles/app.css`)
- **60% Neutral Canvas:** `#F8FAFC` (`--bg`), `#FFFFFF` (`--panel`), `#CBD5E1` (`--border`)
- **30% Brand Structure:** `#0A2240` (`--navy`), `#2B6CB0` (`--accent`), `#EBF4FF` (`--surface`)
- **10% Action & Focus:** `#D97706` (`--cta`, Roundel Saffron primary CTA)
- **Status Palette (WCAG 2.1 AA):** Allowed `#15803D`, Denied `#B91C1C`, Review `#7A4B00` on `#FFF4D6`, Unknown `#475569`, Error `#5B21B6`.

## 3. Accessibility Checklist
- [x] Contrast: Body `#0F172A` on `#FFFFFF` (>14:1 AAA); muted `#475569` on `#FFFFFF` (>7:1); solid verdict banners pass WCAG AA.
- [x] Keyboard & Focus: Full `Tab` order with `2px solid #2B6CB0` (`2px` offset) visible focus ring and `44x44px` minimum targets.
- [x] ARIA & Landmarks: Semantic `<header>`, `<nav aria-label="Main navigation">`, `<nav aria-label="Breadcrumb">`, `<main>`, `<footer>`, `aria-live="polite"` on Gate verdicts.
- [x] Responsive: 12-column / adaptive CSS grids stack cleanly at `1024x768`, `1920x1080`, and `3840x2160`.
