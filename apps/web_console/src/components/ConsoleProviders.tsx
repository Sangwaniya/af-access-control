import { useEffect, type ReactNode } from "react";
import { InternationalizationProvider } from "@astryxdesign/core/i18n";
import { Theme } from "@astryxdesign/core/theme";
import { defaultThemeSlug, themes } from "../astryx-themes";

export type ColorMode = "light" | "dark";

const COLOR_MODE_STORAGE_KEY = "afs_sulur_color_mode";

export const FIELD_LABEL_OVERRIDES = {
  en: {
    "@astryx.field.required": "*",
    "@astryx.field.optional": "",
  },
} as const;

export function readStoredColorMode(): ColorMode {
  try {
    const raw = window.localStorage.getItem(COLOR_MODE_STORAGE_KEY);
    if (raw === "light" || raw === "dark") {
      return raw;
    }
  } catch {
    // Ignore storage constraints
  }
  return "dark";
}

export function saveStoredColorMode(mode: ColorMode): void {
  try {
    window.localStorage.setItem(COLOR_MODE_STORAGE_KEY, mode);
  } catch {
    // Ignore storage constraints
  }
}

interface ConsoleProvidersProps {
  mode?: ColorMode;
  children: ReactNode;
}

export function ConsoleProviders({
  mode = "dark",
  children,
}: ConsoleProvidersProps) {
  useEffect(() => {
    try {
      document.documentElement.dataset.theme = mode;
      document.documentElement.dataset.astryxScheme = mode;
      document.documentElement.style.colorScheme = mode;
    } catch {
      // Non-DOM safeguard
    }
  }, [mode]);

  useEffect(() => {
    if (typeof document === "undefined" || typeof window === "undefined") {
      return undefined;
    }

    const OVERRIDDEN_ATTR = "data-afs-fixed-anchor";
    const ANCHORED_SELECTOR = "[data-layer-anchored]";
    let lastTriggerEl: HTMLElement | null = null;
    let lastTriggerAt = 0;
    let isApplyingLayout = false;
    const pendingTimers = new Set<number>();

    function supportsFullCssAnchor(): boolean {
      if (typeof CSS === "undefined" || typeof CSS.supports !== "function") {
        return false;
      }
      return (
        CSS.supports("position-anchor", "--a") &&
        CSS.supports("anchor-name", "--a") &&
        CSS.supports("top", "calc(anchor(outside) - 0px)") &&
        CSS.supports("inset-inline-start", "anchor(inside)") &&
        CSS.supports("min-width", "anchor-size(width)")
      );
    }

    function isPopoverOpen(layer: HTMLElement): boolean {
      try {
        if (layer.matches(":popover-open")) {
          return true;
        }
      } catch {
        // Browsers/jsdom without :popover-open selector fall back to display check.
      }
      return layer.style.display === "block" || layer.style.display === "flex";
    }

    function normalizeTriggerBox(el: HTMLElement): HTMLElement {
      return el.closest<HTMLElement>(".astryx-selector, [data-astryx-pressable]") ?? el;
    }

    function findElementControllingId(targetId: string, layer: HTMLElement): HTMLElement | null {
      if (!targetId) return null;
      const esc =
        typeof CSS !== "undefined" && typeof CSS.escape === "function"
          ? CSS.escape(targetId)
          : targetId.replace(/(["\\])/g, "\\$1");
      const matches = document.querySelectorAll<HTMLElement>(
        `[aria-controls="${esc}"], [aria-describedby="${esc}"]`
      );
      for (const el of matches) {
        if (!layer.contains(el)) {
          return normalizeTriggerBox(el);
        }
      }
      return null;
    }

    function findAnchorTrigger(layer: HTMLElement): HTMLElement | null {
      if (layer.id) {
        const direct = findElementControllingId(layer.id, layer);
        if (direct) return direct;
      }

      const ownedRegions = layer.querySelectorAll<HTMLElement>("[id]");
      for (const region of ownedRegions) {
        const trigger = findElementControllingId(region.id, layer);
        if (trigger) return trigger;
      }

      const anchorToken =
        (layer.style as unknown as Record<string, string>).positionAnchor?.trim() || "";
      if (anchorToken) {
        const candidates = document.querySelectorAll<HTMLElement>("[style*='anchor-name']");
        for (const el of candidates) {
          const val =
            (el.style as unknown as Record<string, string>).anchorName ??
            el.getAttribute("style") ??
            "";
          if (val.includes(anchorToken)) {
            return normalizeTriggerBox(el);
          }
        }
      }

      const expanded = document.querySelectorAll<HTMLElement>(
        '[role="combobox"][aria-expanded="true"], [aria-haspopup][aria-expanded="true"]'
      );
      for (const el of expanded) {
        if (!layer.contains(el) && !el.closest('nav[aria-label="Side navigation"]')) {
          return normalizeTriggerBox(el);
        }
      }

      if (
        lastTriggerEl &&
        lastTriggerEl.isConnected &&
        !layer.contains(lastTriggerEl) &&
        Date.now() - lastTriggerAt < 2000
      ) {
        return normalizeTriggerBox(lastTriggerEl);
      }

      return null;
    }

    function setImportantStyle(el: HTMLElement, prop: string, val: string) {
      if (
        el.style.getPropertyValue(prop) === val &&
        el.style.getPropertyPriority(prop) === "important"
      ) {
        return;
      }
      el.style.setProperty(prop, val, "important");
    }

    function clearFixedOverride(layer: HTMLElement) {
      if (!layer.hasAttribute(OVERRIDDEN_ATTR)) return;
      layer.removeAttribute(OVERRIDDEN_ATTR);
      layer.style.removeProperty("min-width");
      layer.style.removeProperty("max-height");
      layer.style.removeProperty("overflow-y");
      layer.style.removeProperty("top");
      layer.style.removeProperty("left");
    }

    function ensureAnchoredBelowTrigger(layer: HTMLElement, allowUnopened = false) {
      if (isApplyingLayout) return;
      const openNow = isPopoverOpen(layer);
      if (!openNow && !allowUnopened) return;

      const trigger = findAnchorTrigger(layer);
      if (!trigger) return;

      const a = trigger.getBoundingClientRect();
      if (a.width === 0 && a.height === 0) return;

      const fullAnchorSupported = supportsFullCssAnchor();
      if (fullAnchorSupported && !layer.hasAttribute(OVERRIDDEN_ATTR)) {
        if (!openNow) return;
        const p = layer.getBoundingClientRect();
        const driftedToCorner =
          (p.top <= 12 && p.left <= 12 && (a.top > 30 || a.left > 30)) ||
          (p.top <= 10 && a.top > 40) ||
          (p.left <= 10 && a.left > 40) ||
          Math.abs(p.left - a.left) > Math.max(200, a.width);
        if (!driftedToCorner) return;
      }

      isApplyingLayout = true;
      try {
        if (!layer.hasAttribute(OVERRIDDEN_ATTR)) {
          layer.setAttribute(OVERRIDDEN_ATTR, "true");
        }
        const minWidth = Math.max(Math.round(a.width), 180);
        const spaceBelow = window.innerHeight - a.bottom - 12;
        const spaceAbove = a.top - 12;
        const rawHeight = layer.scrollHeight > 0 ? layer.scrollHeight : 220;
        const openAbove = spaceBelow < 160 && spaceAbove > spaceBelow;
        const maxH = openAbove
          ? Math.max(120, Math.min(320, spaceAbove - 6))
          : Math.max(120, Math.min(320, spaceBelow));
        const finalH = Math.min(Math.max(rawHeight, 80), maxH);
        const top = openAbove ? Math.max(8, a.top - finalH - 4) : Math.max(8, a.bottom + 4);
        const width = Math.max(a.width, layer.offsetWidth || minWidth);
        const left = Math.min(Math.max(8, a.left), Math.max(8, window.innerWidth - width - 8));

        setImportantStyle(layer, "min-width", `${minWidth}px`);
        setImportantStyle(layer, "max-height", `${Math.round(maxH)}px`);
        if (rawHeight > maxH) {
          setImportantStyle(layer, "overflow-y", "auto");
        } else {
          layer.style.removeProperty("overflow-y");
        }
        setImportantStyle(layer, "top", `${Math.round(top)}px`);
        setImportantStyle(layer, "left", `${Math.round(left)}px`);
      } finally {
        isApplyingLayout = false;
      }
    }

    function syncAllOpenLayers() {
      if (isApplyingLayout) return;
      const layers = document.querySelectorAll<HTMLElement>(ANCHORED_SELECTOR);
      for (const layer of layers) {
        if (isPopoverOpen(layer)) {
          ensureAnchoredBelowTrigger(layer);
        }
      }
    }

    function onInteractionCapture(event: Event) {
      const target = event.target;
      if (!(target instanceof HTMLElement)) return;
      if (target.closest(ANCHORED_SELECTOR)) return;
      const candidate = target.closest<HTMLElement>(
        '.astryx-selector, [role="combobox"], [aria-haspopup], [data-astryx-pressable], button'
      );
      if (candidate && !candidate.closest('nav[aria-label="Side navigation"]')) {
        lastTriggerEl = candidate;
        lastTriggerAt = Date.now();
      }
    }

    function onLayerBeforeToggle(event: Event) {
      const target = event.target;
      if (!(target instanceof HTMLElement)) return;
      if (!target.hasAttribute("data-layer-anchored")) return;

      const toggleEvt = event as Event & { newState?: string };
      if (toggleEvt.newState === "open") {
        ensureAnchoredBelowTrigger(target, !supportsFullCssAnchor());
      } else {
        clearFixedOverride(target);
      }
    }

    function onLayerToggle(event: Event) {
      const target = event.target;
      if (!(target instanceof HTMLElement)) return;
      if (!target.hasAttribute("data-layer-anchored")) return;

      const toggleEvt = event as Event & { newState?: string };
      if (toggleEvt.newState === "open") {
        ensureAnchoredBelowTrigger(target);
        requestAnimationFrame(() => ensureAnchoredBelowTrigger(target));
        const timerId = window.setTimeout(() => {
          pendingTimers.delete(timerId);
          ensureAnchoredBelowTrigger(target);
        }, 25);
        pendingTimers.add(timerId);
      } else {
        clearFixedOverride(target);
      }
    }

    const observer =
      typeof MutationObserver !== "undefined"
        ? new MutationObserver(() => syncAllOpenLayers())
        : null;
    observer?.observe(document.body, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ["style", "data-layer-anchored"],
    });

    document.addEventListener("pointerdown", onInteractionCapture, true);
    document.addEventListener("keydown", onInteractionCapture, true);
    document.addEventListener("beforetoggle", onLayerBeforeToggle, true);
    document.addEventListener("toggle", onLayerToggle, true);
    window.addEventListener("resize", syncAllOpenLayers);
    window.addEventListener("scroll", syncAllOpenLayers, true);
    return () => {
      observer?.disconnect();
      for (const timerId of pendingTimers) {
        window.clearTimeout(timerId);
      }
      pendingTimers.clear();
      document.removeEventListener("pointerdown", onInteractionCapture, true);
      document.removeEventListener("keydown", onInteractionCapture, true);
      document.removeEventListener("beforetoggle", onLayerBeforeToggle, true);
      document.removeEventListener("toggle", onLayerToggle, true);
      window.removeEventListener("resize", syncAllOpenLayers);
      window.removeEventListener("scroll", syncAllOpenLayers, true);
    };
  }, []);

  return (
    <InternationalizationProvider
      locale="en"
      overrides={FIELD_LABEL_OVERRIDES}
    >
      <Theme theme={themes[defaultThemeSlug]} mode={mode}>
        {children}
      </Theme>
    </InternationalizationProvider>
  );
}
