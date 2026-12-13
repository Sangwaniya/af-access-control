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
          padding: "2rem 1.25rem",
          display: "grid",
          gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))",
          gap: "1.75rem",
        }}
      >
        <div>
          <div style={{ display: "flex", alignItems: "center", gap: "0.65rem", marginBottom: "0.55rem" }}>
            <img
              src="/images/iaf/iaf-crest.svg"
              alt="Official Indian Air Force Crest"
              style={{ width: 34, height: 34, objectFit: "contain" }}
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
            style={{ fontSize: "1.15rem", fontWeight: 600, marginBottom: "0.35rem" }}
          >
            नभः स्पृशं दीप्तम्
          </div>
          <p
            style={{
              margin: 0,
              fontSize: "0.82rem",
              color: "var(--iaf-ink-muted-dark)",
              lineHeight: 1.5,
            }}
          >
            Touch the Sky with Glory — Coimbatore, Tamil Nadu (11°00′49″N 77°09′35″E).
            Home to No. 18 Squadron &ldquo;Flying Bullets&rdquo; and No. 45 Squadron
            &ldquo;Flying Daggers&rdquo;.
          </p>
        </div>

        <div>
          <div className="iaf-hud-label" style={{ marginBottom: "0.45rem" }}>
            PUBLIC SPECIFICATION SOURCES
          </div>
          <ul
            style={{
              margin: 0,
              paddingLeft: "1rem",
              fontSize: "0.78rem",
              color: "var(--iaf-ink-muted-dark)",
              lineHeight: 1.6,
            }}
          >
            <li>HAL Tejas LCA performance figures: Hindustan Aeronautics Limited (hal-india.co.in)</li>
            <li>No. 45 Sqn (Jul 2016) &amp; No. 18 Sqn (May 2020) Sulur induction: PIB / MoD releases</li>
          </ul>
        </div>

        <div>
          <div className="iaf-hud-label" style={{ marginBottom: "0.45rem" }}>
            IMAGE CREDITS (GODL-INDIA)
          </div>
          <ul
            style={{
              margin: 0,
              paddingLeft: "1rem",
              fontSize: "0.75rem",
              color: "var(--iaf-ink-muted-dark)",
              lineHeight: 1.55,
            }}
          >
            <li>HAL Tejas LA-5018 (Sqn 18): Ministry of Defence — commons.wikimedia.org</li>
            <li>HAL Tejas SP-07 (Sqn 45): Indian Air Force — commons.wikimedia.org</li>
            <li>14 Tejas over Sulur &amp; Flight Line: Indian Air Force — commons.wikimedia.org</li>
            <li>IAF Pilots &amp; Formation Flypast: Indian Air Force — commons.wikimedia.org</li>
            <li>Official IAF Crest &amp; Roundel: GODL-India / Public Domain — commons.wikimedia.org</li>
          </ul>
        </div>
      </div>
    </footer>
  );
}
