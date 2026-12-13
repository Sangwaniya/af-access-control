import { useEffect, useRef, useState } from "react";
import { useInView, useReducedMotion } from "framer-motion";

interface StatCounterProps {
  value: number;
  decimals?: number;
  suffix?: string;
  prefix?: string;
}

function formatStat(value: number, decimals: number): string {
  return decimals > 0
    ? value.toFixed(decimals)
    : Math.round(value).toLocaleString("en-IN");
}

function AnimatedStatCounter({
  value,
  decimals = 0,
  suffix = "",
  prefix = "",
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
      {formatStat(display, decimals)}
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
        {formatStat(props.value, props.decimals ?? 0)}
        {props.suffix ?? ""}
      </span>
    );
  }
  return <AnimatedStatCounter {...props} />;
}
