import type { ReactNode } from "react";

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

/** A term and its value, in a <dl>. */
export function Fact({ term, children }: { term: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="text-muted-foreground">{term}</dt>
      <dd className="tabular-nums">{children}</dd>
    </div>
  );
}

/** A table in a card, scrolling sideways when it is wider than its place. */
export function Table({
  head,
  caption,
  children,
}: {
  head: readonly ReactNode[];
  caption?: string;
  children: ReactNode;
}) {
  return (
    <div className="overflow-x-auto rounded-xl border bg-card">
      <table className="w-full text-left text-sm">
        {caption !== undefined && <caption className="sr-only">{caption}</caption>}
        <thead className="text-xs text-muted-foreground">
          <tr className="border-b">
            {head.map((name, i) => (
              <th key={i} scope="col" className="px-3 py-2 font-normal whitespace-nowrap">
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
