/** What the recorder decides about what it has read (ADR 0111), apart from it for the tests. */
import type { components } from "../api/schema";

type Schemas = components["schemas"];

/**
 * What a public file must not hold. The API gives none of it out, and the shop's shoppers are
 * made up; this is for the day when somebody changes that.
 */
const PRIVATE: readonly (readonly [what: string, pattern: RegExp])[] = [
  ["a folder of this computer", /[A-Za-z]:\\\\|\/(?:Users|home)\/|file:\/\//],
  ["an e-mail address", /[\w.+-]+@[\w-]+\.[a-z]{2,}/i],
  ["a token", /\beyJ[\w-]{8,}|Bearer\s/],
  ["a webhook", /webhooks?\//i],
  ["an address with a password", /:\/\/[^/\s"@]*:[^/\s"@]*@/],
  ["a password or a secret", /"[^"]*(?:password|passwd|secret|api_?key)[^"]*"/i],
  // Not Docker's own (172.16.0.0/12): the shop's errors name the database's, and it means
  // nothing outside this computer.
  ["an address in a home or office network", /\b(?:10\.\d{1,3}|192\.168)\.\d{1,3}\.\d{1,3}\b/],
];

/** What the text holds that must not be published; empty if nothing. */
export function privateIn(text: string): string[] {
  return PRIVATE.filter(([, pattern]) => pattern.test(text)).map(([what]) => what);
}

/** A bin whose score has six figures: the pages show three, and 17 are a third of the file. */
export function rounded(bin: Schemas["ScoreBin"]): Schemas["ScoreBin"] {
  return { ...bin, score: Number(bin.score.toPrecision(6)) };
}

/** The file's text, a row a line where that changes nothing, so that a person can read it. */
export function inRows(file: object): string {
  const plain = JSON.stringify(file);
  const rows = plain.replaceAll('"rows":[[', '"rows":[\n[').replaceAll("],[", "],\n[");
  const same = (text: string) => {
    try {
      return JSON.stringify(JSON.parse(text)) === plain;
    } catch {
      return false; // a line break inside a text
    }
  };
  return `${same(rows) ? rows : plain}\n`;
}

/** The traces an incident's page links to. */
export function traceIds(detail: Schemas["IncidentDetail"]): string[] {
  const ids = [
    ...detail.sample_traces,
    ...detail.anomalies.map((row) => row.trace_id),
    ...[...detail.sample_logs, ...detail.error_logs].map((line) => line.trace_id),
  ];
  return [...new Set(ids.filter((id) => id !== null))];
}
