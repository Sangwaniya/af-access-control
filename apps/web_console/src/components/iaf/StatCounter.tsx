import { useEffect, useRef, useState } from "react";
import { useInView, useReducedMotion } from "framer-motion";

interface StatCounterProps {
  value: number;
  decimals?: number;
  suffix?: string;
  prefix?: string;
  useGrouping?: boolean;
}

function formatStat(value: number, decimals: number, useGrouping = true): string {
  if (decimals > 0) {
    return value.toFixed(decimals);
  }
  const rounded = Math.round(value);
  return useGrouping ? rounded.toLocaleString("en-IN") : String(rounded);
}

function AnimatedStatCounter({
  value,
  decimals = 0,
  suffix = "",
  prefix = "",
  useGrouping = true,
}: StatCounterProps) {
  const ref = useRef<HTMLSpanElement | null>(null);
  const inView = useInView(ref, { once: true, amount: 0.4 });
  const prefersReduced = useReducedMotion();
  const [display, setDisplay] = useState<number>(prefersReduced ? value : 0);

  useEffect(() => {
    if (prefersReduced) {
      setDisplay(value);
      return;
    }
    if (!inView) return;

    const durationMs = 700;
    const start = performance.now();
    let rafId = 0;

    function tick(now: number) {
      const elapsed = now - start;
      const t = Math.min(1, elapsed / durationMs);
      const eased = 1 - Math.pow(1 - t, 3);
      setDisplay(value * eased);
      if (t < 1) {
        rafId = requestAnimationFrame(tick);
      } else {
        setDisplay(value);
      }
    }

    rafId = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(rafId);
  }, [inView, prefersReduced, value]);

  return (
    <span ref={ref} className="afs-mono">
      {prefix}
      {formatStat(display, decimals, useGrouping)}
      {suffix}
    </span>
  );
}

/**
 * Counts up once when scrolled into view. Honors prefers-reduced-motion
 * and falls back cleanly when IntersectionObserver is unavailable.
 */
export function StatCounter(props: StatCounterProps) {
  if (typeof IntersectionObserver === "undefined") {
    return (
      <span className="afs-mono">
        {props.prefix ?? ""}
        {formatStat(props.value, props.decimals ?? 0, props.useGrouping ?? true)}
        {props.suffix ?? ""}
      </span>
    );
  }
  return <AnimatedStatCounter {...props} />;
}
