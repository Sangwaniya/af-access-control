import type { ReactNode } from "react";

interface HudFrameProps {
  caption?: string;
  coordinates?: string;
  children: ReactNode;
  className?: string;
}

/**
 * Editorial military corner-bracket frame with optional monospace figure caption.
 * Uses CSS tokens from station_theme.css; zero hardcoded colors.
 */
export function HudFrame({
  caption,
  coordinates,
  children,
  className = "",
}: HudFrameProps) {
  return (
    <div className={`iaf-hud-frame ${className}`.trim()}>
      <span className="iaf-hud-bracket iaf-hud-bracket--tl" aria-hidden="true" />
      <span className="iaf-hud-bracket iaf-hud-bracket--tr" aria-hidden="true" />
      <span className="iaf-hud-bracket iaf-hud-bracket--bl" aria-hidden="true" />
      <span className="iaf-hud-bracket iaf-hud-bracket--br" aria-hidden="true" />

      {(caption || coordinates) && (
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            gap: "0.75rem",
            padding: "0.45rem 0.75rem",
            borderBottom: "1px solid var(--iaf-border-hairline)",
          }}
        >
          {caption && <span className="iaf-hud-label">{caption}</span>}
          {coordinates && (
            <span className="iaf-hud-label" style={{ opacity: 0.85 }}>
              {coordinates}
            </span>
          )}
        </div>
      )}

      {children}
    </div>
  );
}
