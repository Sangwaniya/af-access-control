import { Component, Suspense, lazy, useEffect, useState, type ReactNode } from "react";

const LazyJetCanvas = lazy(() => import("./JetCanvasInner"));

class WebGlErrorBoundary extends Component<
  { children: ReactNode },
  { hasError: boolean }
> {
  state = { hasError: false };
  static getDerivedStateFromError() {
    return { hasError: true };
  }
  render() {
    if (this.state.hasError) return null;
    return this.props.children;
  }
}

function canUseWebGl(): boolean {
  if (typeof window === "undefined" || typeof document === "undefined") {
    return false;
  }
  if (window.innerWidth < 768) {
    return false;
  }
  if (
    typeof window.matchMedia === "function" &&
    window.matchMedia("(prefers-reduced-motion: reduce)").matches
  ) {
    return false;
  }
  try {
    const canvas = document.createElement("canvas");
    return Boolean(
      canvas.getContext("webgl2") || canvas.getContext("webgl")
    );
  } catch {
    return false;
  }
}

/**
 * Lazy-loaded 3D HAL Tejas delta-wing scene.
 * Falls back cleanly to the static Tejas photograph on mobile,
 * reduced-motion, or non-WebGL environments.
 */
export function JetScene() {
  const [enabled, setEnabled] = useState(false);

  useEffect(() => {
    setEnabled(canUseWebGl());
  }, []);

  if (!enabled) {
    return null;
  }

  return (
    <WebGlErrorBoundary>
      <Suspense fallback={null}>
        <div
          aria-hidden="true"
          style={{
            position: "absolute",
            inset: 0,
            pointerEvents: "none",
            zIndex: 2,
          }}
        >
          <LazyJetCanvas />
        </div>
      </Suspense>
    </WebGlErrorBoundary>
  );
}
