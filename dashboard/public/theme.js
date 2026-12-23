// The dashboard's theme, applied before the first paint (ADR 0069) by src/theme.ts's rule:
// the choice kept in this browser ("light" or "dark"), else the system's. A classic script
// of its own, not inline, so that a Content-Security-Policy of script-src 'self' allows it.
(() => {
  let theme = null;
  try {
    theme = localStorage.getItem("theme");
  } catch {
    // storage refused (a private window, a setting): the system's
  }
  const dark =
    theme === "dark" ||
    (theme !== "light" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.classList.toggle("dark", dark);
  document.documentElement.style.colorScheme = dark ? "dark" : "light";
})();
