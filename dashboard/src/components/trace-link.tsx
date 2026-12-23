import type { ReactNode } from "react";
import { Link, useLocation } from "react-router";

/** A link to a trace's page, whose back link returns to this view, its address kept. */
export function TraceLink({
  traceId,
  className,
  label,
  tabIndex,
  children,
}: {
  traceId: string;
  className: string;
  label?: string;
  tabIndex?: number;
  children: ReactNode;
}) {
  const { pathname, search } = useLocation();
  return (
    <Link
      to={`/traces/${traceId}`}
      state={{ back: `${pathname}${search}` }}
      className={className}
      aria-label={label}
      tabIndex={tabIndex}
    >
      {children}
    </Link>
  );
}
