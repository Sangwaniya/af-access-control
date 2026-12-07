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
