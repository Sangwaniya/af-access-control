import { useEffect, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";
import { HudFrame } from "./HudFrame";

const IAF_EASE = [0.22, 1, 0.36, 1] as const;

const AFTER_LOGIN_PHOTOS = [
  {
    src: "/images/tejas/tejas-sq18-flight-1024.webp",
    alt: "HAL Tejas LA-5018 of No. 18 Squadron Flying Bullets in flight",
    label: "FIG. 01 • TEJAS MK1A (NO. 18 SQN)",
  },
  {
    src: "/images/sulur/sulur-flight-line-1024.webp",
    alt: "HAL Tejas aircraft on the flight line at Air Force Station Sulur",
    label: "FIG. 02 • AFS SULUR FLIGHT LINE",
  },
  {
    src: "/images/tejas/tejas-formation-1024.webp",
    alt: "Fourteen HAL Tejas aircraft flying in formation over Air Force Station Sulur",
    label: "FIG. 03 • 14-AIRCRAFT FORMATION",
  },
] as const;

/**
 * Editorial IAF welcome banner with automatic Tejas/Sulur photo cycling
 * shown on the after-login console shell.
 */
export function StationWelcomeBanner() {
  const prefersReduced = useReducedMotion();
  const [photoIdx, setPhotoIdx] = useState(0);
  const current = AFTER_LOGIN_PHOTOS[photoIdx] ?? AFTER_LOGIN_PHOTOS[0];

  // Automatic photo cycling every 4.5 seconds
  useEffect(() => {
    if (prefersReduced) return;
    const id = window.setInterval(() => {
      setPhotoIdx((prev) => (prev + 1) % AFTER_LOGIN_PHOTOS.length);
    }, 4500);
    return () => window.clearInterval(id);
  }, [prefersReduced]);

  const inner = (
    <div style={{ marginBottom: "1.25rem" }}>
      <HudFrame
        caption={current.label}
        coordinates="AFS SULUR • 43 WING • 11°00′49″N 77°09′35″E"
      >
        <div
          style={{
            position: "relative",
            overflow: "hidden",
            minHeight: 168,
            display: "flex",
            alignItems: "center",
            justifyContent: "space-between",
            flexWrap: "wrap",
            gap: "1rem",
            padding: "1.25rem 1.4rem",
            background: "var(--iaf-navy)",
            color: "var(--iaf-offwhite)",
          }}
        >
          {/* Auto-cycling Tejas / Sulur Photo Backdrop */}
          <AnimatePresence mode="wait">
            <motion.img
              key={current.src}
              src={current.src}
              alt={current.alt}
              initial={prefersReduced ? false : { opacity: 0, scale: 1.05 }}
              animate={{ opacity: 0.38, scale: 1 }}
              exit={prefersReduced ? undefined : { opacity: 0 }}
              transition={{ duration: 0.85, ease: IAF_EASE }}
              style={{
                position: "absolute",
                inset: 0,
                width: "100%",
                height: "100%",
                objectFit: "cover",
                pointerEvents: "none",
              }}
            />
          </AnimatePresence>
          <div
            aria-hidden="true"
            style={{
              position: "absolute",
              inset: 0,
              background:
                "linear-gradient(100deg, rgba(10,26,51,0.94) 0%, rgba(10,26,51,0.78) 55%, rgba(0,48,143,0.42) 100%)",
              pointerEvents: "none",
            }}
          />

          {/* Official Crest + Welcome Message */}
          <div
            style={{
              position: "relative",
              zIndex: 2,
              display: "flex",
              alignItems: "center",
              gap: "1rem",
              flex: "1 1 320px",
            }}
          >
            <img
              src="/images/iaf/iaf-crest.svg"
              alt="Official Indian Air Force Crest"
              style={{ width: 52, height: 52, objectFit: "contain", flexShrink: 0 }}
            />
            <div>
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: "0.5rem",
                  marginBottom: "0.25rem",
                }}
              >
                <img
                  src="/images/iaf/iaf-roundel.svg"
                  alt="Indian Air Force Roundel"
                  style={{ width: 16, height: 16, objectFit: "contain" }}
                />
                <span className="iaf-hud-label">
                  TRIDENT ACCESS MANAGEMENT • 43 WING
                </span>
              </div>
              <h2
                style={{
                  margin: 0,
                  fontFamily: "var(--font-heading)",
                  fontSize: "1.45rem",
                  fontWeight: 700,
                  lineHeight: 1.2,
                  color: "var(--iaf-offwhite)",
                }}
              >
                Captain Nikhil का Air Force Station Sulur — Trident Access Management में स्वागत है
              </h2>
              <div
                style={{
                  marginTop: "0.3rem",
                  fontSize: "0.82rem",
                  color: "var(--iaf-ink-muted-dark)",
                }}
              >
                <span className="iaf-motto" style={{ fontSize: "0.9rem", marginRight: "0.5rem" }}>
                  नभः स्पृशं दीप्तम्
                </span>
                • HAL Tejas Mk1 &amp; Mk1A Operations • Coimbatore
              </div>
            </div>
          </div>
        </div>
      </HudFrame>
    </div>
  );

  if (prefersReduced) {
    return inner;
  }

  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.55, ease: IAF_EASE }}
    >
      {inner}
    </motion.div>
  );
}
