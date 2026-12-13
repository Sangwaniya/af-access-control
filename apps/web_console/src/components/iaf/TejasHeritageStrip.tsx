import { useEffect, useState } from "react";
import { motion, useReducedMotion } from "framer-motion";
import { HudFrame } from "./HudFrame";
import { Reveal } from "./Reveal";
import { StatCounter } from "./StatCounter";

interface GalleryPhoto {
  id: string;
  fig: string;
  title: string;
  caption: string;
  alt: string;
  basePath: string;
  credit: string;
}

const GALLERY_PHOTOS: readonly GalleryPhoto[] = [
  {
    id: "tejas-sq18",
    fig: "FIG. 01 — NO. 18 SQN",
    title: "HAL Tejas LA-5018, Flying Bullets",
    caption: "No. 18 Squadron FOC Tejas aircraft in flight.",
    alt: "HAL Tejas LA-5018 of No. 18 Squadron Flying Bullets in flight",
    basePath: "/images/tejas/tejas-sq18-flight",
    credit: "Ministry of Defence (GODL-India)",
  },
  {
    id: "tejas-sq45",
    fig: "FIG. 02 — NO. 45 SQN",
    title: "HAL Tejas SP-07, Flying Daggers",
    caption: "No. 45 Squadron Tejas performing inverted flight.",
    alt: "HAL Tejas SP-07 of No. 45 Squadron in inverted flight",
    basePath: "/images/tejas/tejas-sq45-flight",
    credit: "Indian Air Force (GODL-India)",
  },
  {
    id: "sulur-flight-line",
    fig: "FIG. 03 — AFS SULUR",
    title: "Tejas on the Sulur Flight Line",
    caption: "Light Combat Aircraft lined up at Air Force Station Sulur, Coimbatore.",
    alt: "HAL Tejas aircraft parked on the flight line at Air Force Station Sulur",
    basePath: "/images/sulur/sulur-flight-line",
    credit: "Indian Air Force (GODL-India)",
  },
  {
    id: "tejas-formation",
    fig: "FIG. 04 — FORMATION",
    title: "14-Aircraft Tejas Formation over Sulur",
    caption: "Fourteen HAL Tejas fighters flying in formation above AFS Sulur.",
    alt: "Fourteen HAL Tejas aircraft flying in formation over Air Force Station Sulur",
    basePath: "/images/tejas/tejas-formation",
    credit: "Indian Air Force (GODL-India)",
  },
  {
    id: "sulur-pilots",
    fig: "FIG. 05 — AIRCREW",
    title: "IAF Pilots Pre-Flight Brief",
    caption: "Indian Air Force pilots on the tarmac prior to Tejas formation sortie.",
    alt: "Indian Air Force pilots walking before a Tejas formation flight at Sulur",
    basePath: "/images/sulur/sulur-pilots",
    credit: "Indian Air Force (GODL-India)",
  },
  {
    id: "sulur-flypast",
    fig: "FIG. 06 — FLYPAST",
    title: "Sulur Formation Flypast",
    caption: "Delta-wing Tejas formation pass over Southern Air Command airspace.",
    alt: "HAL Tejas formation flypast over Air Force Station Sulur",
    basePath: "/images/sulur/sulur-formation-flypast",
    credit: "Indian Air Force (GODL-India)",
  },
];

const TIMELINE_EVENTS = [
  {
    year: "1940",
    title: "Sulur Airfield Established",
    detail: "Constructed near Coimbatore as an operational staging airfield in southern India.",
  },
  {
    year: "1949",
    title: "Indian Air Force Transfer",
    detail: "Assumed by the IAF and developed into a major Southern Air Command base (43 Wing).",
  },
  {
    year: "2016",
    title: "No. 45 Sqn Inducts Tejas",
    detail: "Flying Daggers became the first operational squadron flying the indigenous HAL Tejas.",
  },
  {
    year: "2020",
    title: "No. 18 Sqn Operationalized at Sulur",
    detail: "Flying Bullets stood up with FOC Tejas aircraft at AFS Sulur in May 2020.",
  },
  {
    year: "2026",
    title: "Trident Gate & Station Command",
    detail: "Unified biometric, ANPR, and visitor perimeter console for 43 Wing operations.",
  },
] as const;

function makeSrcSet(basePath: string) {
  return `${basePath}-640.webp 640w, ${basePath}-1024.webp 1024w, ${basePath}-1600.webp 1600w`;
}

function FleetTiltCard({
  photo,
  onSelect,
}: {
  photo: GalleryPhoto;
  onSelect: (p: GalleryPhoto) => void;
}) {
  const prefersReduced = useReducedMotion();
  const [tilt, setTilt] = useState({ rx: 0, ry: 0 });

  function handleMouseMove(e: React.MouseEvent<HTMLDivElement>) {
    if (prefersReduced) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const px = (e.clientX - rect.left) / rect.width - 0.5;
    const py = (e.clientY - rect.top) / rect.height - 0.5;
    // Max 6 degrees tilt
    setTilt({ rx: -py * 6, ry: px * 6 });
  }

  return (
    <motion.div
      onMouseMove={handleMouseMove}
      onMouseLeave={() => setTilt({ rx: 0, ry: 0 })}
      animate={prefersReduced ? undefined : { rotateX: tilt.rx, rotateY: tilt.ry }}
      transition={{ duration: 0.35, ease: [0.22, 1, 0.36, 1] }}
      style={{ perspective: 900, transformStyle: "preserve-3d" }}
    >
      <HudFrame caption={photo.fig} coordinates="11°00′N 77°09′E">
        <button
          type="button"
          onClick={() => onSelect(photo)}
          style={{
            display: "block",
            width: "100%",
            padding: 0,
            border: "none",
            background: "transparent",
            textAlign: "left",
            cursor: "pointer",
            color: "inherit",
          }}
        >
          <div style={{ position: "relative", aspectRatio: "16 / 10", overflow: "hidden" }}>
            <img
              src={`${photo.basePath}-1024.webp`}
              srcSet={makeSrcSet(photo.basePath)}
              sizes="(max-width: 768px) 100vw, 33vw"
              alt={photo.alt}
              loading="lazy"
              style={{
                width: "100%",
                height: "100%",
                objectFit: "cover",
                display: "block",
              }}
            />
            <div
              aria-hidden="true"
              style={{
                position: "absolute",
                inset: 0,
                background:
                  "linear-gradient(180deg, rgba(10,26,51,0.05) 35%, rgba(10,26,51,0.88) 100%)",
              }}
            />
          </div>
          <div style={{ padding: "0.9rem 1rem" }}>
            <h3
              style={{
                margin: "0 0 0.25rem 0",
                fontFamily: "var(--font-heading)",
                fontSize: "1.15rem",
                fontWeight: 700,
              }}
            >
              {photo.title}
            </h3>
            <p
              style={{
                margin: 0,
                fontSize: "0.83rem",
                color: "var(--color-text-secondary)",
                lineHeight: 1.45,
              }}
            >
              {photo.caption}
            </p>
          </div>
        </button>
      </HudFrame>
    </motion.div>
  );
}

export function TejasHeritageStrip() {
  const [lightboxPhoto, setLightboxPhoto] = useState<GalleryPhoto | null>(null);

  useEffect(() => {
    if (!lightboxPhoto) return;
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setLightboxPhoto(null);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [lightboxPhoto]);

  return (
    <section
      aria-label="HAL Tejas and Air Force Station Sulur overview"
      className="iaf-grid-backdrop"
      style={{
        borderTop: "1px solid var(--iaf-border-hairline)",
        backgroundColor: "var(--color-background-body)",
      }}
    >
      {/* Aircraft-name marquee */}
      <div
        style={{
          overflow: "hidden",
          borderBottom: "1px solid var(--iaf-border-hairline)",
          padding: "0.65rem 0",
          background: "var(--iaf-navy-deep)",
          color: "var(--iaf-offwhite)",
        }}
      >
        <div className="iaf-marquee-track iaf-hud-label">
          <span>HAL TEJAS MK1 • NO. 45 SQN FLYING DAGGERS</span>
          <span>•</span>
          <span>HAL TEJAS MK1A • NO. 18 SQN FLYING BULLETS</span>
          <span>•</span>
          <span>AFS SULUR • 43 WING • SOUTHERN AIR COMMAND</span>
          <span>•</span>
          <span>COIMBATORE • 11°00′49″N 77°09′35″E</span>
          <span>•</span>
          <span>HAL TEJAS MK1 • NO. 45 SQN FLYING DAGGERS</span>
          <span>•</span>
          <span>HAL TEJAS MK1A • NO. 18 SQN FLYING BULLETS</span>
          <span>•</span>
          <span>AFS SULUR • 43 WING • SOUTHERN AIR COMMAND</span>
        </div>
      </div>

      <div
        style={{
          maxWidth: "1240px",
          margin: "0 auto",
          padding: "3rem 1.25rem",
          display: "flex",
          flexDirection: "column",
          gap: "3.25rem",
        }}
      >
        {/* Asymmetric Split: Station Mission + Public Tejas Figures */}
        <Reveal>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))",
              gap: "2rem",
              alignItems: "start",
            }}
          >
            <div>
              <div className="iaf-hud-label" style={{ marginBottom: "0.5rem" }}>
                STATION BRIEF • 43 WING
              </div>
              <h2
                style={{
                  margin: "0 0 0.75rem 0",
                  fontFamily: "var(--font-heading)",
                  fontSize: "2rem",
                  lineHeight: 1.1,
                }}
              >
                Indigenous Delta-Wing Operations at Sulur
              </h2>
              <p
                style={{
                  margin: 0,
                  fontSize: "0.95rem",
                  color: "var(--color-text-secondary)",
                  lineHeight: 1.65,
                  maxWidth: "56ch",
                }}
              >
                Air Force Station Sulur anchors Southern Air Command&apos;s Light Combat
                Aircraft fleet. Home to No. 45 Squadron (&ldquo;Flying Daggers&rdquo;) and
                No. 18 Squadron (&ldquo;Flying Bullets&rdquo;), the base pairs high-sortie
                HAL Tejas operations with strict perimeter, biometric, and flight-line
                access discipline.
              </p>
            </div>

            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(2, minmax(130px, 1fr))",
                gap: "1rem",
              }}
            >
              <HudFrame caption="MAX SPEED">
                <div style={{ padding: "0.85rem 1rem" }}>
                  <div style={{ fontSize: "1.65rem", fontWeight: 700, color: "var(--iaf-gold)" }}>
                    Mach <StatCounter value={1.6} decimals={1} suffix="+" />
                  </div>
                  <div className="iaf-hud-label" style={{ marginTop: "0.2rem" }}>
                    HAL TEJAS LCA
                  </div>
                </div>
              </HudFrame>
              <HudFrame caption="SERVICE CEILING">
                <div style={{ padding: "0.85rem 1rem" }}>
                  <div style={{ fontSize: "1.65rem", fontWeight: 700 }}>
                    <StatCounter value={50000} suffix=" ft" />
                  </div>
                  <div className="iaf-hud-label" style={{ marginTop: "0.2rem" }}>
                    OPERATIONAL ALT
                  </div>
                </div>
              </HudFrame>
              <HudFrame caption="LOAD FACTOR">
                <div style={{ padding: "0.85rem 1rem" }}>
                  <div style={{ fontSize: "1.65rem", fontWeight: 700 }}>
                    +<StatCounter value={8.5} decimals={1} suffix="g" />
                  </div>
                  <div className="iaf-hud-label" style={{ marginTop: "0.2rem" }}>
                    G-ENVELOPE (-3.5g)
                  </div>
                </div>
              </HudFrame>
              <HudFrame caption="STATION EST.">
                <div style={{ padding: "0.85rem 1rem" }}>
                  <div style={{ fontSize: "1.65rem", fontWeight: 700 }}>
                    <StatCounter value={1940} useGrouping={false} />
                  </div>
                  <div className="iaf-hud-label" style={{ marginTop: "0.2rem" }}>
                    SULUR, COIMBATORE, TN
                  </div>
                </div>
              </HudFrame>
            </div>
          </div>
        </Reveal>

        {/* Fleet & Gallery Grid */}
        <Reveal delay={0.08}>
          <div style={{ marginBottom: "1rem" }}>
            <div className="iaf-hud-label" style={{ marginBottom: "0.35rem" }}>
              FLIGHT LINE &amp; SQUADRONS • CLICK ANY FRAME TO INSPECT
            </div>
            <h2
              style={{
                margin: 0,
                fontFamily: "var(--font-heading)",
                fontSize: "1.75rem",
              }}
            >
              HAL Tejas &amp; AFS Sulur Archive
            </h2>
          </div>

          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))",
              gap: "1.25rem",
            }}
          >
            {GALLERY_PHOTOS.map((photo) => (
              <FleetTiltCard
                key={photo.id}
                photo={photo}
                onSelect={setLightboxPhoto}
              />
            ))}
          </div>
        </Reveal>

        {/* Heritage Timeline */}
        <Reveal delay={0.1}>
          <div className="iaf-hud-label" style={{ marginBottom: "0.35rem" }}>
            CHRONOLOGY • 1940–2026
          </div>
          <h2
            style={{
              margin: "0 0 1.25rem 0",
              fontFamily: "var(--font-heading)",
              fontSize: "1.75rem",
            }}
          >
            AFS Sulur Heritage
          </h2>
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fit, minmax(200px, 1fr))",
              gap: "1rem",
              borderTop: "1px solid var(--iaf-border-hairline)",
              paddingTop: "1.25rem",
            }}
          >
            {TIMELINE_EVENTS.map((ev) => (
              <div
                key={ev.year}
                style={{
                  borderLeft: "2px solid var(--iaf-saffron)",
                  paddingLeft: "0.85rem",
                }}
              >
                <div
                  className="afs-mono"
                  style={{ fontSize: "1rem", fontWeight: 700, color: "var(--iaf-gold)" }}
                >
                  {ev.year}
                </div>
                <div
                  style={{
                    fontFamily: "var(--font-heading)",
                    fontSize: "1.05rem",
                    fontWeight: 600,
                    margin: "0.2rem 0",
                  }}
                >
                  {ev.title}
                </div>
                <p
                  style={{
                    margin: 0,
                    fontSize: "0.8rem",
                    color: "var(--color-text-secondary)",
                    lineHeight: 1.5,
                  }}
                >
                  {ev.detail}
                </p>
              </div>
            ))}
          </div>
        </Reveal>
      </div>

      {/* Keyboard-Accessible Lightbox */}
      {lightboxPhoto && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={lightboxPhoto.title}
          onClick={() => setLightboxPhoto(null)}
          style={{
            position: "fixed",
            inset: 0,
            zIndex: 9998,
            background: "rgba(7, 19, 38, 0.92)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            padding: "1.5rem",
          }}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            style={{ maxWidth: 960, width: "100%" }}
          >
            <HudFrame
              caption={lightboxPhoto.fig}
              coordinates={lightboxPhoto.credit}
            >
              <img
                src={`${lightboxPhoto.basePath}-1600.webp`}
                alt={lightboxPhoto.alt}
                style={{
                  width: "100%",
                  maxHeight: "72vh",
                  objectFit: "contain",
                  display: "block",
                  background: "var(--iaf-navy-deep)",
                }}
              />
              <div
                style={{
                  padding: "0.85rem 1rem",
                  display: "flex",
                  justifyContent: "space-between",
                  alignItems: "center",
                  gap: "1rem",
                  flexWrap: "wrap",
                  color: "var(--iaf-offwhite)",
                }}
              >
                <div>
                  <div style={{ fontFamily: "var(--font-heading)", fontSize: "1.15rem", fontWeight: 700 }}>
                    {lightboxPhoto.title}
                  </div>
                  <div style={{ fontSize: "0.82rem", color: "var(--iaf-ink-muted-dark)" }}>
                    {lightboxPhoto.caption}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() => setLightboxPhoto(null)}
                  autoFocus
                  style={{
                    background: "transparent",
                    border: "1px solid var(--iaf-border-strong)",
                    color: "var(--iaf-offwhite)",
                    fontFamily: "var(--font-mono)",
                    fontSize: "0.75rem",
                    padding: "0.4rem 0.85rem",
                    cursor: "pointer",
                  }}
                >
                  CLOSE [ESC]
                </button>
              </div>
            </HudFrame>
          </div>
        </div>
      )}
    </section>
  );
}
