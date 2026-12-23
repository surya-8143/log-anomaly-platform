import { useQuery } from "@tanstack/react-query";
import { ArrowLeft } from "lucide-react";
import type { ReactNode } from "react";
import { Link, useLocation, useParams } from "react-router";
import { ApiError, answer } from "@/api/client";
import { useApi } from "@/api/context";
import { ChartFigure } from "@/charts/chart-figure";
import { clock, duration, moment, precise, value } from "@/charts/format";
import { spanOf } from "@/charts/timeline";
import { TimelineChart, TimelineTable } from "@/charts/timeline-chart";
import { LogLevel } from "@/components/log-level";
import { ServiceName } from "@/components/service-name";
import { Refused, Waiting } from "@/components/states";
import { SEVERITY, Status } from "@/components/status";
import { TraceLink } from "@/components/trace-link";
import {
  MAX_ANOMALIES,
  detectedAfter,
  listFrom,
  notified,
  ordinal,
  samplesOf,
  servicesOf,
  startedBy,
  timelineOf,
  unusualFor,
  type Detail,
  type FaultMatch,
} from "./incidents-data";

type LogLine = Detail["sample_logs"][number];

/**
 * One incident (PLAN 7.2, ADR 0066): what it is, the chaos fault behind it if any, its
 * timeline, its services, the templates its services wrote most, sample requests and error
 * lines. An open one is read again every 30 seconds.
 */
export function IncidentPage() {
  const { api } = useApi();
  const incidentId = useParams()["incidentId"] ?? "";
  const back = listFrom(useLocation().state);
  const query = useQuery({
    queryKey: ["incident", incidentId],
    queryFn: () =>
      answer(
        api.GET("/api/incidents/{incident_id}", {
          params: { path: { incident_id: incidentId } },
        }),
      ),
    refetchInterval: (q) => (q.state.data?.status === "open" ? 30_000 : false),
    retry: (count, error) => !(error instanceof ApiError && error.status === 404) && count < 3,
  });

  return (
    <section className="flex flex-col gap-6">
      <Link
        to={back}
        className="inline-flex w-fit items-center gap-1.5 text-sm text-muted-foreground hover:text-foreground"
      >
        <ArrowLeft className="size-4" aria-hidden /> Incidents
      </Link>
      {query.isPending ? (
        <Waiting>Reading the incident…</Waiting>
      ) : query.isError ? (
        query.error instanceof ApiError && query.error.status === 404 ? (
          <p role="alert" className="text-sm text-destructive">
            No incident has the ID {incidentId}.
          </p>
        ) : (
          <Refused error={query.error} />
        )
      ) : (
        <Body detail={query.data} now={query.dataUpdatedAt} />
      )}
    </section>
  );
}

function Body({ detail, now }: { detail: Detail; now: number }) {
  const lanes = timelineOf(detail, now);
  const domain = spanOf(lanes);
  const opened = Date.parse(detail.opened_at);
  const label = "The incident's timeline: its chaos fault, its services' anomalies, and itself";
  return (
    <>
      <header className="flex flex-col gap-1">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <h1 className="text-xl font-semibold">Incident</h1>
          <Status
            level={SEVERITY[detail.severity] ?? "warning"}
            label={detail.severity}
            className="font-medium capitalize"
          />
          <span className="text-sm capitalize">{detail.status}</span>
        </div>
        <p className="font-mono text-sm break-all text-muted-foreground">{detail.incident_id}</p>
      </header>

      <dl className="grid grid-cols-[repeat(auto-fill,minmax(12rem,1fr))] gap-x-6 gap-y-3 text-sm">
        <Fact term="Began">{moment(new Date(detail.started_at))}</Fact>
        <Fact term="Unusual for">{duration(unusualFor(detail))}</Fact>
        <Fact term="First anomaly found">{clock(new Date(detail.detected_at))}</Fact>
        <Fact term="Opened">{clock(new Date(opened))}</Fact>
        <Fact term="Resolved">
          {detail.resolved_at === null
            ? "Not yet"
            : `${clock(new Date(detail.resolved_at))}, after ${duration(Date.parse(detail.resolved_at) - opened)}`}
        </Fact>
        <Fact term="Unusual minutes">{value(detail.windows)}</Fact>
        <Fact term="Unusual requests">{value(detail.traces)}</Fact>
      </dl>

      <GroundTruth faults={detail.faults} />

      {domain !== null && (
        <ChartFigure
          title="Timeline"
          description={`${detail.faults.length > 0 ? "The chaos fault (hatched: the 2 minutes after it was healed), each" : "Each"} service's unusual minutes (bars) and requests (dots), and the incident from when it opened, with what happened to it (diamonds). ${
            detail.anomalies.length >= MAX_ANOMALIES ? `Its first ${MAX_ANOMALIES} anomalies.` : ""
          }`}
          chart={<TimelineChart label={label} lanes={lanes} domain={domain} />}
          table={<TimelineTable caption={label} lanes={lanes} />}
        />
      )}

      <Part title="What happened to it">
        <ol className="flex flex-col gap-2 text-sm">
          {detail.timeline.map((event, i) => (
            <li key={i} className="flex flex-wrap items-center gap-x-4 gap-y-1">
              <span className="w-28 tabular-nums">{precise(new Date(event.at))}</span>
              <Status
                level={SEVERITY[event.severity] ?? "warning"}
                label={`${event.kind}: ${event.severity}`}
                className="w-48 capitalize"
              />
              <span className="text-muted-foreground">{notified(event.notification)}</span>
            </li>
          ))}
        </ol>
      </Part>

      <Part title="Its services">
        <Table head={["Service", "Alerted", "Error lines", "A silent minute"]}>
          {servicesOf(detail).map((row, i) => (
            <tr key={row.service} className="border-b last:border-0">
              <td className="px-3 py-2">
                <ServiceName service={row.service} />
              </td>
              <td className="px-3 py-2">{ordinal(i + 1)}</td>
              <td className="px-3 py-2">
                {row.errors ? <Status level="serious" label="Yes" /> : "No"}
              </td>
              <td className="px-3 py-2">
                {row.silent ? <Status level="critical" label="Yes" /> : "No"}
              </td>
            </tr>
          ))}
        </Table>
        {detail.unseen.length > 0 && (
          <>
            <p className="text-sm text-muted-foreground">
              Lines unlike any the model saw in training, the most first:
            </p>
            <Table head={["Key", "Lines"]}>
              {detail.unseen.map((unseen) => (
                <tr key={unseen.key} className="border-b last:border-0">
                  <td className="px-3 py-2 font-mono text-xs wrap-break-word">{unseen.key}</td>
                  <td className="px-3 py-2 tabular-nums">{value(unseen.lines)}</td>
                </tr>
              ))}
            </Table>
          </>
        )}
      </Part>

      <Part
        title="What its services wrote most"
        about="The templates of its services' lines while it was unusual, the most first."
      >
        {detail.templates.length === 0 ? (
          <p className="text-sm text-muted-foreground">No lines in its span.</p>
        ) : (
          <Templates templates={detail.templates} />
        )}
      </Part>

      <Part
        title="Sample requests"
        about="Requests the detector found unusual, with their lines while the incident was."
      >
        {samplesOf(detail).length === 0 ? (
          <p className="text-sm text-muted-foreground">No unusual request.</p>
        ) : (
          samplesOf(detail).map((sample) => (
            <div key={sample.traceId} className="flex flex-col gap-2">
              <TraceLink
                traceId={sample.traceId}
                className="w-fit font-mono text-xs underline underline-offset-4"
                label={`The trace ${sample.traceId}: every line, in every service`}
              >
                Trace {sample.traceId}
              </TraceLink>
              <LogTable lines={sample.lines} traceLinks={false} />
            </div>
          ))
        )}
      </Part>

      <Part
        title="Error lines"
        about="Its services' lines at error or worse while it was unusual: the first 20."
      >
        {detail.error_logs.length === 0 ? (
          <p className="text-sm text-muted-foreground">No error lines.</p>
        ) : (
          <LogTable lines={detail.error_logs} traceLinks />
        )}
      </Part>
    </>
  );
}

function GroundTruth({ faults }: { faults: readonly FaultMatch[] }) {
  return (
    <Part
      title="Chaos ground truth"
      about="A chaos fault was behind it when one of its anomalies meets the fault's span: from its injection to 2 minutes after it was healed."
    >
      {faults.length === 0 ? (
        <p className="text-sm">
          No chaos fault meets its anomalies: a false alarm, or a problem chaos did not cause.
        </p>
      ) : (
        <ul className="flex flex-col gap-3">
          {faults.map((fault) => {
            const after = detectedAfter(fault);
            return (
              <li key={fault.id} className="flex flex-col gap-2 rounded-xl border bg-card p-4">
                <p className="font-medium">
                  Fault {fault.id}: {fault.scenario}{" "}
                  <span className="font-normal text-muted-foreground">on {fault.target}</span>
                </p>
                <dl className="grid grid-cols-[repeat(auto-fill,minmax(11rem,1fr))] gap-x-6 gap-y-2 text-sm">
                  <Fact term="Injected">
                    {fault.started_at === null ? "Never" : precise(new Date(fault.started_at))}
                  </Fact>
                  <Fact term="Healed">
                    {fault.ended_at === null ? "Still in place" : precise(new Date(fault.ended_at))}
                  </Fact>
                  <Fact term="Status">
                    <span className="capitalize">{fault.status}</span>
                  </Fact>
                  <Fact term="Started by">{startedBy(fault)}</Fact>
                </dl>
                <p className="text-sm">
                  {after === null
                    ? null
                    : after >= 0
                      ? `The incident took its first sign ${duration(after)} after the injection`
                      : `The incident took its first sign ${duration(-after)} before the injection: two clocks disagree`}
                  {`; ${fault.signals} of its anomalies meet the fault.`}
                </p>
              </li>
            );
          })}
        </ul>
      )}
    </Part>
  );
}

function Templates({ templates }: { templates: Detail["templates"] }) {
  const most = Math.max(1, ...templates.map((t) => t.lines));
  return (
    <Table head={["Template", "Lines"]}>
      {templates.map((template) => (
        <tr key={template.template_id} className="border-b last:border-0">
          <td className="w-full px-3 py-2 font-mono text-xs wrap-break-word">
            {template.template ?? `Template ${template.template_id}, its text not stored`}
          </td>
          <td className="px-3 py-2">
            <span className="flex items-center justify-end gap-2">
              <span className="tabular-nums">{value(template.lines)}</span>
              <span className="h-2 w-24 shrink-0" aria-hidden>
                <span
                  className="block h-2 rounded-r-sm"
                  style={{
                    width: `${(template.lines / most) * 100}%`,
                    background: "var(--chart-reference)",
                  }}
                />
              </span>
            </span>
          </td>
        </tr>
      ))}
    </Table>
  );
}

function LogTable({ lines, traceLinks }: { lines: readonly LogLine[]; traceLinks: boolean }) {
  return (
    <div className="overflow-x-auto rounded-xl border bg-card">
      <table className="w-full text-left font-mono text-xs">
        <thead className="text-muted-foreground">
          <tr className="border-b">
            <th scope="col" className="px-3 py-2 font-normal">
              Time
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
            {traceLinks && (
              <th scope="col" className="px-3 py-2 font-normal">
                Trace
              </th>
            )}
          </tr>
        </thead>
        <tbody>
          {lines.map((line) => (
            <tr key={line.event_id} className="border-b last:border-0">
              <td className="px-3 py-1.5 whitespace-nowrap tabular-nums">
                {precise(new Date(line.time))}
              </td>
              <td className="px-3 py-1.5">
                <ServiceName service={line.service} />
              </td>
              <td className="px-3 py-1.5">
                <LogLevel severity={line.severity} />
              </td>
              <td className="px-3 py-1.5 wrap-break-word">{line.message}</td>
              {traceLinks && (
                <td className="px-3 py-1.5 whitespace-nowrap">
                  {line.trace_id === null ? (
                    <span className="text-muted-foreground">none</span>
                  ) : (
                    <TraceLink
                      traceId={line.trace_id}
                      className="underline underline-offset-2"
                      label={`The trace ${line.trace_id}: every line, in every service`}
                    >
                      {line.trace_id.slice(0, 8)}
                    </TraceLink>
                  )}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Part({ title, about, children }: { title: string; about?: string; children: ReactNode }) {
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

function Fact({ term, children }: { term: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="text-muted-foreground">{term}</dt>
      <dd className="tabular-nums">{children}</dd>
    </div>
  );
}

function Table({ head, children }: { head: readonly string[]; children: ReactNode }) {
  return (
    <div className="overflow-x-auto rounded-xl border bg-card">
      <table className="w-full text-left text-sm">
        <thead className="text-xs text-muted-foreground">
          <tr className="border-b">
            {head.map((name) => (
              <th key={name} scope="col" className="px-3 py-2 font-normal whitespace-nowrap">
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
