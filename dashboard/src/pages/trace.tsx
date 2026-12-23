import { skipToken, useInfiniteQuery } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import { Link, useLocation, useParams } from "react-router";
import { answer } from "@/api/client";
import { useApi } from "@/api/context";
import { moment, offset, span, value } from "@/charts/format";
import { LogLevel } from "@/components/log-level";
import { ServiceName } from "@/components/service-name";
import { Answer } from "@/components/states";
import { Status } from "@/components/status";
import { Button } from "@/components/ui/button";
import { HISTORY } from "./live-logs-data";
import { backTo, isTraceId, sinceStart, summary } from "./trace-data";

/**
 * One request's lines, in every service it went through, from its first line (PLAN 7.2,
 * ADR 0065): `/traces/<trace ID>`, linked from each line that has one.
 */
export function Trace() {
  const { api } = useApi();
  const traceId = useParams()["traceId"] ?? "";
  const back = backTo(useLocation().state);
  const valid = isTraceId(traceId);
  const pages = useInfiniteQuery({
    queryKey: ["trace", traceId],
    queryFn: valid
      ? ({ pageParam }) =>
          answer(
            api.GET("/api/logs", {
              params: {
                query: {
                  trace_id: traceId,
                  order: "oldest",
                  limit: HISTORY,
                  ...(pageParam === null ? {} : { cursor: pageParam }),
                },
              },
            }),
          )
      : skipToken,
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next,
  });

  const lines = pages.data?.pages.flatMap((page) => page.items) ?? [];
  const about = summary(lines);

  return (
    <section className="flex flex-col gap-4">
      <Link
        to={back.to}
        className="inline-flex w-fit items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="size-4" aria-hidden /> {back.label}
      </Link>
      <header>
        <h1 className="text-xl font-semibold">Trace</h1>
        <p className="font-mono text-sm break-all text-muted-foreground">{traceId}</p>
      </header>

      {!valid ? (
        <p role="alert" className="text-sm text-destructive">
          That is not a trace ID: a trace ID is 32 hexadecimal digits.
        </p>
      ) : (
        <Answer query={pages} waiting="Reading the trace’s lines…">
          {() =>
            about === null ? (
              <p className="text-sm text-muted-foreground">
                No line has this trace. Log lines are kept for 7 days by default.
              </p>
            ) : (
              <>
                <ul className="flex flex-wrap items-center gap-x-6 gap-y-2 text-sm">
                  <li>Began {moment(new Date(about.start))}</li>
                  <li>{span(about.durationMs)} from first line to last</li>
                  <li>
                    {value(lines.length)} {lines.length === 1 ? "line" : "lines"}
                    {pages.hasNextPage && " so far"}
                  </li>
                  <li>
                    {about.errors === 0 ? (
                      <Status level="good" label="No errors" />
                    ) : (
                      <Status
                        level="serious"
                        label={`${about.errors} ${about.errors === 1 ? "error" : "errors"}`}
                      />
                    )}
                  </li>
                  <li className="flex flex-wrap items-center gap-3" aria-label="Services">
                    {about.services.map((service) => (
                      <ServiceName key={service} service={service} />
                    ))}
                  </li>
                </ul>

                <div className="overflow-x-auto rounded-xl border bg-card">
                  <table className="w-full text-left font-mono text-xs">
                    <caption className="sr-only">The trace&apos;s lines, from its first</caption>
                    <thead className="text-muted-foreground">
                      <tr className="border-b">
                        <th scope="col" className="px-3 py-2 text-right font-normal">
                          After
                        </th>
                        <th scope="col" className="px-3 py-2 font-normal">
                          Service
                        </th>
                        <th scope="col" className="px-3 py-2 font-normal">
                          Level
                        </th>
                        <th scope="col" className="w-full px-3 py-2 font-normal">
                          Message
                        </th>
                        <th scope="col" className="px-3 py-2 font-normal">
                          Span
                        </th>
                      </tr>
                    </thead>
                    <tbody>
                      {lines.map((line) => (
                        <tr key={line.event_id} className="border-b last:border-0">
                          <td className="px-3 py-1.5 text-right whitespace-nowrap tabular-nums">
                            {offset(sinceStart(line.time, about.start))}
                          </td>
                          <td className="px-3 py-1.5">
                            <ServiceName service={line.service} />
                          </td>
                          <td className="px-3 py-1.5">
                            <LogLevel severity={line.severity} />
                          </td>
                          <td className="px-3 py-1.5 wrap-break-word">{line.message}</td>
                          <td className="px-3 py-1.5 text-muted-foreground">
                            {line.span_id ?? "none"}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
                {pages.hasNextPage && (
                  <Button
                    variant="outline"
                    size="sm"
                    className="w-fit"
                    aria-busy={pages.isFetchingNextPage}
                    onClick={() => {
                      if (!pages.isFetchingNextPage) void pages.fetchNextPage();
                    }}
                  >
                    {pages.isFetchingNextPage ? "Reading…" : `The next ${HISTORY} lines`}
                  </Button>
                )}
              </>
            )
          }
        </Answer>
      )}
    </section>
  );
}
