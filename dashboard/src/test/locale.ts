// Every test's date locale, wherever it runs (vite.config.ts; ADR 0071). The page writes
// dates in the reader's own way (charts/format.ts: `Intl.DateTimeFormat(undefined, …)`),
// and Node takes that default from the system: en-IN on the laptop, en-US in CI. Pinned to
// CI's here, as the time zone is, so a test that passes on the laptop passes in CI. It runs
// before the code under test, which makes its formatters when it is imported.
const SYSTEMS = Intl.DateTimeFormat;

function inEnglishUs(
  locales?: string | readonly string[],
  options?: Intl.DateTimeFormatOptions,
): Intl.DateTimeFormat {
  return new SYSTEMS(locales ?? "en-US", options);
}
inEnglishUs.prototype = SYSTEMS.prototype;
inEnglishUs.supportedLocalesOf = SYSTEMS.supportedLocalesOf;

Intl.DateTimeFormat = inEnglishUs as unknown as typeof Intl.DateTimeFormat;
