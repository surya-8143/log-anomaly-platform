import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

/** The page's parts: a titled section, a fact in a definition list, and a table in a card. */

/** A part of a page, with its title and what it shows. */
export function Part({
  title,
  about,
  children,
}: {
  title: string;
  about?: string | undefined;
  children: ReactNode;
}) {
  return (
    <section className="flex flex-col gap-3">
      <div>
        <h2 className="font-medium">{title}</h2>
        {about !== undefined && <p className="text-sm text-muted-foreground">{about}</p>}
      </div>
      {children}
    </section>
  );
}

/** A <dl> of facts: two to a row on a phone, more as the page widens. */
export const FACTS = "grid grid-cols-[repeat(auto-fill,minmax(9rem,1fr))] gap-x-6 gap-y-3 text-sm";

/** A term and its value, in a <dl>. */
export function Fact({ term, children }: { term: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="text-muted-foreground">{term}</dt>
      <dd className="tabular-nums">{children}</dd>
    </div>
  );
}

/**
 * The cells of a column a narrow table folds (`folded`): shown from 32rem of table, and
 * below that in the row's first cells as a `Folded` line (ADR 0070).
 */
export const FOLDS = "hidden @lg:table-cell";

/** A row's folded columns, under its own cell's value, while the table is narrow. */
export function Folded({ children }: { children: ReactNode }) {
  return (
    <span className="mt-0.5 block font-sans text-xs text-muted-foreground @lg:hidden">
      {children}
    </span>
  );
}

/**
 * A table in a card, scrolling sideways when it is wider than its place. The columns of
 * `folded` (their indexes) are hidden while it is narrow: their cells take `FOLDS`.
 */
export function Table({
  head,
  caption,
  folded = [],
  children,
}: {
  head: readonly ReactNode[];
  caption?: string;
  folded?: readonly number[];
  children: ReactNode;
}) {
  return (
    <div className="@container overflow-x-auto rounded-xl border bg-card">
      <table className="w-full text-left text-sm">
        {caption !== undefined && <caption className="sr-only">{caption}</caption>}
        <thead className="text-xs text-muted-foreground">
          <tr className="border-b">
            {head.map((name, i) => (
              <th
                key={i}
                scope="col"
                className={cn(
                  "px-3 py-2 font-normal whitespace-nowrap",
                  folded.includes(i) && FOLDS,
                )}
              >
                {name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}
