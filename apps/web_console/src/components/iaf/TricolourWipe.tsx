import { useEffect, useState } from "react";
import { AnimatePresence, motion, useReducedMotion } from "framer-motion";

const SESSION_KEY = "iaf_sulur_intro_seen";

/**
 * Short (<1.4s) skippable tricolour wipe shown once per browser session.
 */
export function TricolourWipe() {
  const prefersReduced = useReducedMotion();
  const [visible, setVisible] = useState<boolean>(() => {
    if (typeof window === "undefined") return false;
    try {
      return window.sessionStorage.getItem(SESSION_KEY) !== "1";
    } catch {
      return false;
    }
  });

  useEffect(() => {
    if (prefersReduced) {
      setVisible(false);
      return;
    }
    if (!visible) return;

    try {
      window.sessionStorage.setItem(SESSION_KEY, "1");
    } catch {
      // Ignore storage restrictions
    }

    const timer = window.setTimeout(() => {
      setVisible(false);
    }, 1250);

    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") {
        setVisible(false);
      }
    }
    window.addEventListener("keydown", onKey);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener("keydown", onKey);
    };
  }, [prefersReduced, visible]);

  if (prefersReduced) return null;

  return (
    <AnimatePresence>
      {visible && (
        <motion.div
          role="dialog"
          aria-label="Air Force Station Sulur intro"
          initial={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.45, ease: [0.22, 1, 0.36, 1] }}
          style={{
            position: "fixed",
            inset: 0,
            zIndex: 9999,
            background: "var(--iaf-navy)",
            color: "var(--iaf-offwhite)",
            display: "flex",
            flexDirection: "column",
            justifyContent: "center",
            alignItems: "center",
            padding: "2rem",
          }}
        >
          <motion.img
            src="/images/iaf/iaf-crest.svg"
            alt="Official Indian Air Force Crest"
            initial={{ opacity: 0, scale: 0.92 }}
            animate={{ opacity: 1, scale: 1 }}
            transition={{ duration: 0.45, ease: [0.22, 1, 0.36, 1] }}
            style={{ width: 68, height: 68, objectFit: "contain", marginBottom: "0.75rem" }}
          />
          <motion.div
            initial={{ scaleX: 0 }}
            animate={{ scaleX: 1 }}
            transition={{ duration: 0.65, ease: [0.22, 1, 0.36, 1] }}
            className="iaf-tricolour-hairline"
            style={{ maxWidth: 340, transformOrigin: "left center", marginBottom: "1.25rem" }}
          />
          <motion.div
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.45, delay: 0.15, ease: [0.22, 1, 0.36, 1] }}
            style={{ textAlign: "center" }}
          >
            <div className="iaf-hud-label" style={{ marginBottom: "0.4rem" }}>
              43 WING • AIR FORCE STATION SULUR
            </div>
            <div className="iaf-motto" style={{ fontSize: "1.35rem", fontWeight: 600 }}>
              नभः स्पृशं दीप्तम्
            </div>
          </motion.div>
          <button
            type="button"
            onClick={() => setVisible(false)}
            style={{
              marginTop: "1.5rem",
              background: "transparent",
              border: "1px solid var(--iaf-border-strong)",
              color: "var(--iaf-offwhite)",
              fontFamily: "var(--font-mono)",
              fontSize: "0.7rem",
              letterSpacing: "0.1em",
              padding: "0.35rem 0.75rem",
              cursor: "pointer",
            }}
          >
            SKIP INTRO
          </button>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
