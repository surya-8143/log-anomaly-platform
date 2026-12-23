/**
 * The page's theme (PLAN 7.3, ADR 0069): light, dark, or the system's, kept in this browser
 * (localStorage, "theme"). public/theme.js applies it before the first paint, by the same
 * rule, so a dark page never flashes white; this module changes it, follows the system's
 * while the choice is "system", and follows a change made in another tab.
 */
import { useSyncExternalStore } from "react";

export type Theme = "light" | "dark" | "system";
export const THEMES: readonly Theme[] = ["light", "dark", "system"];
export const THEME_KEY = "theme";
const SYSTEM_DARK = "(prefers-color-scheme: dark)";

/** A stored choice, or "system" when there is none or it is not one. */
export function themeOf(stored: string | null): Theme {
  return stored === "light" || stored === "dark" ? stored : "system";
}

/** Whether the page is dark: the choice, or the system's when the choice is "system". */
export function darkFor(theme: Theme, systemDark: boolean): boolean {
  return theme === "dark" || (theme === "system" && systemDark);
}

let current: Theme = "system";
const listeners = new Set<() => void>();

function stored(): string | null {
  try {
    return localStorage.getItem(THEME_KEY);
  } catch {
    return null; // storage refused (a private window, a setting): the system's
  }
}

function apply(): void {
  const dark = darkFor(current, matchMedia(SYSTEM_DARK).matches);
  document.documentElement.classList.toggle("dark", dark);
  document.documentElement.style.colorScheme = dark ? "dark" : "light";
}

function changed(theme: Theme): void {
  current = theme;
  apply();
  for (const listener of listeners) listener();
}

/** Reads the stored choice and follows the system's and other tabs'. Once, at start. */
export function startTheme(): void {
  current = themeOf(stored());
  apply();
  matchMedia(SYSTEM_DARK).addEventListener("change", () => {
    if (current === "system") apply();
  });
  window.addEventListener("storage", (event) => {
    if (event.key === THEME_KEY) changed(themeOf(event.newValue));
  });
}

/** Chooses a theme, and keeps the choice in this browser. */
export function setTheme(theme: Theme): void {
  try {
    if (theme === "system") localStorage.removeItem(THEME_KEY);
    else localStorage.setItem(THEME_KEY, theme);
  } catch {
    // Not kept: this tab still changes.
  }
  changed(theme);
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** The chosen theme; the component draws again when it changes. */
export function useTheme(): Theme {
  return useSyncExternalStore(subscribe, () => current);
}
