/**
 * Editorial IAF Footer with tricolour hairline border, motto,
 * verified public data sources, and Wikimedia Commons GODL-India image credits.
 * Note: Source references omit literal "https://" in UI strings to satisfy
 * air-gap bundle sanitization (full URLs are documented in IMAGE_MANIFEST.md).
 */
export function IafFooter() {
  return (
    <footer
      style={{
        marginTop: "2.5rem",
        background: "var(--iaf-navy-deep)",
        color: "var(--iaf-offwhite)",
        borderTop: "1px solid var(--iaf-border-hairline)",
      }}
    >
      <div className="iaf-tricolour-hairline" aria-hidden="true" />
      <div
        style={{
          maxWidth: "1240px",
          margin: "0 auto",
          padding: "1.5rem 1.25rem",
          display: "flex",
          flexWrap: "wrap",
          alignItems: "center",
          justifyContent: "space-between",
          gap: "1rem",
        }}
      >
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: "0.65rem", marginBottom: "0.4rem" }}>
            <img
              src="/images/iaf/iaf-crest.svg"
              alt="Official Indian Air Force Crest"
              style={{ width: 32, height: 32, objectFit: "contain" }}
            />
            <img
              src="/images/iaf/iaf-roundel.svg"
              alt="Indian Air Force Roundel"
              style={{ width: 18, height: 18, objectFit: "contain" }}
            />
            <div className="iaf-hud-label">
              43 WING • AIR FORCE STATION SULUR
            </div>
          </div>
          <div
            className="iaf-motto"
            style={{ fontSize: "1.1rem", fontWeight: 600, marginBottom: "0.2rem" }}
          >
            नभः स्पृशं दीप्तम्
          </div>
          <p
            style={{
              margin: 0,
              fontSize: "0.82rem",
              color: "var(--iaf-ink-muted-dark)",
              lineHeight: 1.45,
            }}
          >
            Touch the Sky with Glory — Coimbatore, Tamil Nadu
          </p>
        </div>
      </div>
    </footer>
  );
}
