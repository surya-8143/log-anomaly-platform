/**
 * The message contracts for the dashboard's tests (ADR 0027, 0078): contracts/parties.json,
 * the table of who writes and who reads each message, and each message's valid examples
 * as the live feed sends them. Vite reads the files when the tests are built.
 */
import type { Frame } from "@/live/socket";

export interface Contract {
  topic: string;
  headers: Record<string, string>;
  writers: string[];
  readers: string[];
  /** Its type on the live feed; null for a message that never leaves Kafka. */
  frame: string | null;
}

export interface Parties {
  messages: Record<string, Contract>;
  frames: { writers: string[]; readers: string[] };
}

interface Schema {
  properties: Record<string, unknown>;
}

const loaded = import.meta.glob<Parties>("../../../contracts/parties.json", {
  eager: true,
  import: "default",
});
const schemas = import.meta.glob<Schema>("../../../contracts/*.schema.json", {
  eager: true,
  import: "default",
});
const valid = import.meta.glob<Record<string, unknown>>(
  "../../../contracts/examples/*/valid/*.json",
  {
    eager: true,
    import: "default",
  },
);

export const parties: Parties = Object.values(loaded)[0]!;

/** One valid example, framed as platform-api frames it. */
export interface Framed {
  schema: string;
  name: string;
  frame: Frame;
}

/**
 * The valid examples of every message the live feed sends, each as its frame: `data` has
 * only the fields its contract names, as platform-api sends it (its own contract test
 * checks that).
 */
export function framedExamples(): Framed[] {
  return Object.entries(valid).flatMap(([path, message]) => {
    const [schema = "", , file = ""] = path.split("/").slice(-3);
    const type = parties.messages[schema]?.frame;
    if (type === null || type === undefined) return [];
    const named = Object.keys(schemas[`../../../contracts/${schema}.schema.json`]!.properties);
    const data = Object.fromEntries(Object.entries(message).filter(([key]) => named.includes(key)));
    // A Frame by its contract: the example keeps its schema (contracts/test checks that).
    const frame = { type, data } as unknown as Frame;
    return [{ schema, name: file.replace(/\.json$/, ""), frame }];
  });
}
