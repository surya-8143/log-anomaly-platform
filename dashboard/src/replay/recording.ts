/**
 * A recording of the platform (ADR 0111): what platform-api answered and sent during a real
 * outage, each thing with the moment it was seen, so that the page can be answered as the API
 * answered then. replay/record.ts writes the file and the page reads it, so this file has
 * nothing of a browser or of Node, and imports types only.
 *
 * The file has to stay under 1 MB (pre-commit), and most of it is log lines. So rows are
 * written as columns: a time as microseconds since the recording's start, and a value that
 * comes back often as its place in a list. Nothing is lost: what is read is what was written.
 */
import type { components } from "../api/schema";

export type Schemas = components["schemas"];

/** A line as the live feed sent it. The API's own lines have no template and no stream. */
export type Line = Schemas["LogLine"] & { template: string | null; stream: string | null };

/** Something, and when it was first seen so. */
export type At<T> = readonly [at: string, value: T];

/** What the pages filter or look up: each row again whenever it changed. */
export interface Tables {
  scores: Schemas["ScoreBin"]; // a minute each
  anomalies: Schemas["Anomaly"];
  incidents: Schemas["Incident"];
  incident: Schemas["IncidentDetail"];
  faults: Schemas["Fault"];
  fault: Schemas["FaultDetail"];
}
export type TableName = keyof Tables;
export const TABLES = [
  "scores",
  "anomalies",
  "incidents",
  "incident",
  "faults",
  "fault",
] as const satisfies readonly TableName[];

export interface Recording {
  start: string; // the moments that are played: from here
  end: string; // to here
  fault: number; // the ID of the fault it is about
  tables: { [Name in TableName]: At<Tables[Name]>[] };
  /** Whole answers, by question ("health", "templates 3600000"): each time it changed. */
  answers: Record<string, At<object>[]>;
  lines: At<Line>[]; // in the order they came
}

/** Rows with the same fields, as columns. */
export interface Group {
  names: string[];
  times: string[]; // the fields written as microseconds since the recording's start
  few: Record<string, unknown[]>; // the fields written as a place in this list
  rows: unknown[][];
}

export interface RecordingFile {
  version: 1;
  start: string;
  end: string;
  fault: number;
  tables: { [Name in TableName]: Group[] };
  answers: Record<string, { at: string; rest: object; items: Group[] | null }[]>;
  lines: Group[];
}

type Row = Record<string, unknown>;

// ------------------------------------------------------------------ times
const TIME = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.(\d{6}|\d{3}))?Z$/;

/** A time as microseconds since 1970, or null if it is not one of the API's or JavaScript's. */
export function micros(text: unknown): number | null {
  if (typeof text !== "string") return null;
  const match = TIME.exec(text);
  if (match === null) return null;
  const ms = Date.parse(text);
  return Number.isNaN(ms) ? null : ms * 1_000 + Number((match[1] ?? "").slice(3));
}

/** The time as the API writes it: without a fraction when that is zero, else six digits. */
export function written(us: number): string {
  const text = new Date(Math.floor(us / 1_000)).toISOString();
  const fraction = text.slice(20, 23) + String(us % 1_000).padStart(3, "0");
  return `${text.slice(0, 19)}${fraction === "000000" ? "" : `.${fraction}`}Z`;
}

function isTime(value: unknown): boolean {
  const us = micros(value);
  return us !== null && written(us) === value;
}

// ------------------------------------------------------------------ rows as columns
const size = (value: unknown) => JSON.stringify(value).length + 1;

/** Rows as columns, those with the same fields together. */
export function pack(rows: readonly object[], start: string): Group[] {
  const origin = micros(start);
  if (origin === null) throw new Error(`not a time: ${start}`);
  const alike = new Map<string, Row[]>();
  for (const row of rows as readonly Row[]) {
    const names = JSON.stringify(Object.keys(row));
    const group = alike.get(names);
    if (group === undefined) alike.set(names, [row]);
    else group.push(row);
  }
  return [...alike].map(([key, group]) => {
    const names = JSON.parse(key) as string[];
    const times: string[] = [];
    const few: Record<string, unknown[]> = {};
    const columns = names.map((name) => {
      const values = group.map((row) => row[name]);
      const given = values.filter((value) => value !== null);
      if (given.length > 0 && given.every(isTime)) {
        times.push(name);
        return values.map((value) => (value === null ? null : (micros(value) ?? 0) - origin));
      }
      // In a list, if that is shorter.
      const texts = values.map((value) => JSON.stringify(value));
      const list = [...new Set(texts)];
      const places = new Map(list.map((text, place) => [text, place]));
      const asPlaces = texts.map((text) => places.get(text) ?? 0);
      const parsed = list.map((text) => JSON.parse(text) as unknown);
      if (size(parsed) + size(asPlaces) >= size(values)) return values;
      few[name] = parsed;
      return asPlaces;
    });
    return { names, times, few, rows: group.map((_, i) => columns.map((column) => column[i])) };
  });
}

/** The rows again; the groups' one after the other. */
export function unpack(groups: readonly Group[], start: string): Row[] {
  const origin = micros(start) ?? 0;
  return groups.flatMap(({ names, times, few, rows }) => {
    const read = names.map((name): ((value: unknown) => unknown) => {
      if (times.includes(name))
        return (value) => (value === null ? null : written(Number(value) + origin));
      const list = few[name];
      return list === undefined ? (value) => value : (value) => list[Number(value)];
    });
    return rows.map((row) =>
      Object.fromEntries(names.map((name, i) => [name, read[i]?.(row[i])] as const)),
    );
  });
}

// ------------------------------------------------------------------ the whole file
const AT = "@"; // the moment, beside a row's own fields
const FIELD = "."; // before the name of a line's own field

function flat([at, line]: At<Line>): Row {
  const { attributes, ...rest } = line;
  const fields = Object.entries(attributes).map(([name, value]) => [FIELD + name, value] as const);
  return { [AT]: at, ...rest, ...Object.fromEntries(fields) };
}

function line({ [AT]: at, ...row }: Row): At<Line> {
  const fields = Object.entries(row);
  const own = fields.filter(([name]) => name.startsWith(FIELD));
  const rest = Object.fromEntries(fields.filter(([name]) => !name.startsWith(FIELD)));
  const attributes = Object.fromEntries(own.map(([name, value]) => [name.slice(1), value]));
  return [String(at), { ...rest, attributes } as unknown as Line];
}

const byTime = ([a]: At<unknown>, [b]: At<unknown>) => (micros(a) ?? 0) - (micros(b) ?? 0);

export function toFile(recording: Recording): RecordingFile {
  const { start, end, fault } = recording;
  const table = (name: TableName) =>
    pack(
      recording.tables[name].map(([at, row]) => ({ [AT]: at, ...row })),
      start,
    );
  const answers = Object.entries(recording.answers).map(([question, given]) => {
    const kept = given.map(([at, answer]) => {
      const { items, ...rest } = answer as { items?: object[] };
      const packed = items === undefined ? null : pack(items, start);
      // Their order has to stay, and it does within one group.
      if (packed !== null && packed.length > 1) throw new Error(`${question}: items differ`);
      return { at, rest, items: packed };
    });
    return [question, kept] as const;
  });
  return {
    version: 1,
    start,
    end,
    fault,
    tables: Object.fromEntries(
      TABLES.map((name) => [name, table(name)]),
    ) as RecordingFile["tables"],
    answers: Object.fromEntries(answers),
    lines: pack(recording.lines.map(flat), start),
  };
}

export function fromFile(file: RecordingFile): Recording {
  const { start, end, fault } = file;
  const table = (name: TableName) =>
    unpack(file.tables[name], start)
      .map(({ [AT]: at, ...row }): At<object> => [String(at), row])
      .sort(byTime);
  const answers = Object.entries(file.answers).map(([question, given]) => {
    const read = given.map(({ at, rest, items }): At<object> => [
      at,
      items === null ? rest : { ...rest, items: unpack(items, start) },
    ]);
    return [question, read] as const;
  });
  return {
    start,
    end,
    fault,
    tables: Object.fromEntries(
      TABLES.map((name) => [name, table(name)]),
    ) as unknown as Recording["tables"],
    answers: Object.fromEntries(answers),
    lines: unpack(file.lines, start).map(line).sort(byTime),
  };
}
