import type { ReactNode } from "react";
import { motion, useReducedMotion } from "framer-motion";

interface RevealProps {
  children: ReactNode;
  delay?: number;
  y?: number;
  className?: string;
}

const IAF_EASE = [0.22, 1, 0.36, 1] as const;

/**
 * Restrained editorial reveal on scroll/mount. Honors prefers-reduced-motion.
 */
export function Reveal({
  children,
  delay = 0,
  y = 14,
  className,
}: RevealProps) {
  const prefersReduced = useReducedMotion();

  if (prefersReduced || typeof IntersectionObserver === "undefined") {
    return <div className={className}>{children}</div>;
  }

  return (
    <motion.div
      className={className}
      initial={{ opacity: 0, y }}
      whileInView={{ opacity: 1, y: 0 }}
      viewport={{ once: true, amount: 0.12 }}
      transition={{ duration: 0.55, delay, ease: IAF_EASE }}
    >
      {children}
    </motion.div>
  );
}
