import { defineTheme } from "@astryxdesign/core/theme";
import { neutralTheme } from "@astryxdesign/theme-neutral";

export const colorModes = ["light", "dark"] as const;

export const afsTacticalTheme = defineTheme({
  name: "afs-tactical",
  extends: neutralTheme,

  typography: {
    scale: { base: 14, ratio: 1.18 },
    body: {
      family: "system-ui",
      fallbacks: '-apple-system, "Segoe UI", Roboto, Ubuntu, Cantarell, sans-serif',
    },
    heading: {
      family: "system-ui",
      fallbacks: '-apple-system, "Segoe UI", Roboto, Ubuntu, Cantarell, sans-serif',
      weights: { 1: "bold", 2: "bold", 3: "bold", 4: "bold" },
    },
    code: {
      family: "ui-monospace",
      fallbacks: '"Cascadia Mono", "Ubuntu Mono", Consolas, monospace',
    },
  },

  motion: { fast: 110, medium: 220, slow: 460, ratio: 0.75 },

  tokens: {
    "--color-background-body": ["#f1f5f9", "#070d19"],
    "--color-background-surface": ["#ffffff", "#0f172a"],
    "--color-background-card": ["#ffffff", "#131e33"],
    "--color-background-popover": ["#ffffff", "#18253d"],
    "--color-background-muted": ["#e2e8f0", "#17243a"],

    "--color-accent": ["#1d4ed8", "#38bdf8"],
    "--color-on-accent": ["#ffffff", "#04101d"],
    "--color-accent-muted": ["#dbeafe", "#0c4a6e66"],

    "--color-text-primary": ["#0f172a", "#f8fafc"],
    "--color-text-secondary": ["#475569", "#cbd5e1"],
    "--color-text-disabled": ["#94a3b8", "#64748b"],
    "--color-text-accent": ["#1d4ed8", "#7dd3fc"],

    "--color-icon-primary": ["#0f172a", "#f8fafc"],
    "--color-icon-secondary": ["#475569", "#94a3b8"],
    "--color-icon-accent": ["#1d4ed8", "#38bdf8"],

    "--color-border": ["#cbd5e1", "#263650"],
    "--color-border-emphasized": ["#94a3b8", "#3b5073"],
    "--color-border-control": ["#94a3b8", "#475e80"],

    "--color-info": ["#0284c7", "#38bdf8"],
    "--color-info-muted": ["#e0f2fe", "#0c4a6e66"],
    "--color-on-info": ["#ffffff", "#04101d"],
    "--color-on-info-muted": ["#075985", "#bae6fd"],

    "--color-success": ["#059669", "#10b981"],
    "--color-success-muted": ["#d1fae5", "#064e3b88"],
    "--color-on-success": ["#ffffff", "#022c22"],
    "--color-on-success-muted": ["#065f46", "#6ee7b7"],

    "--color-warning": ["#d97706", "#f59e0b"],
    "--color-warning-muted": ["#fef3c7", "#78350f88"],
    "--color-on-warning": ["#ffffff", "#1f1200"],
    "--color-on-warning-muted": ["#92400e", "#fde68a"],

    "--color-error": ["#dc2626", "#ef4444"],
    "--color-error-muted": ["#fee2e2", "#7f1d1d88"],
    "--color-on-error": ["#ffffff", "#ffffff"],
    "--color-on-error-muted": ["#991b1b", "#fecaca"],

    "--color-text-info": ["#0369a1", "#7dd3fc"],
    "--color-text-success": ["#047857", "#6ee7b7"],
    "--color-text-warning": ["#b45309", "#fcd34d"],
    "--color-text-error": ["#dc2626", "#f87171"],

    "--radius-inner": "0.375rem",
    "--radius-element": "0.55rem",
    "--radius-container": "0.75rem",
    "--radius-page": "1rem",

    "--font-family-body":
      'system-ui, -apple-system, "Segoe UI", Roboto, Ubuntu, Cantarell, sans-serif',
    "--font-family-heading":
      'system-ui, -apple-system, "Segoe UI", Roboto, Ubuntu, Cantarell, sans-serif',
    "--font-family-code":
      'ui-monospace, "Cascadia Mono", "Ubuntu Mono", Consolas, monospace',
  },

  components: {
    card: {
      base: {
        padding: "var(--spacing-4)",
        borderRadius: "var(--radius-container)",
      },
    },
    button: {
      base: {
        borderRadius: "var(--radius-element)",
      },
    },
    badge: {
      base: {
        borderRadius: "var(--radius-full)",
      },
    },
  },
});
