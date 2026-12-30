import { keepPreviousData, skipToken, useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { ApiError, answer } from "@/api/client";
import { useApi } from "@/api/context";
import { ChartFigure } from "@/charts/chart-figure";
import { moment, share, value } from "@/charts/format";
import { TimeChart } from "@/charts/time-chart";
import { TimeTable } from "@/charts/time-table";
import { FACTS, Fact, Part, Table } from "@/components/page-parts";
import { ServiceName } from "@/components/service-name";
import { Answer } from "@/components/states";
import { Status } from "@/components/status";
import { Button } from "@/components/ui/button";
import {
  DRIFT_DEFAULT,
  DRIFT_RANGES,
  EVENTS_PAGE,
  alertLine,
  baselineOf,
  comparison,
  differenceWritten,
  driftSeries,
  driftTotals,
  eventWords,
  metricName,
  metricsOf,
  offsetMinutes,
  otherTags,
  runningState,
  thresholdsOf,
  titleOf,
  tookWords,
  versionOf,
  type Drift,
  type Model,
  type SpreadBin,
} from "./models-data";
import { RetrainingPart } from "./models-retraining";
import { shortName, spanTo } from "./overview-data";
import { DEFAULT_RANGE, seenSince, type Template } from "./templates-data";
import { readCatalog } from "./templates-query";

/**
 * The models (PLAN 7.2, ADR 0053, 0067): what MLflow's registry holds, with each version's
 * evaluation, champion and challenger, and the version the detector runs; how they are
 * trained anew (ADR 0108); whether the shop has drifted from what the window model learned;
 * and what the detector did with its models.
 */
export function Models() {
  const { api } = useApi();
  const models = useQuery({
    queryKey: ["models"],
    queryFn: () => answer(api.GET("/api/models")),
    refetchInterval: 30_000,
  });
  // The same request as the Templates page's, so either page's answer serves the other.
  const templates = useQuery({
    queryKey: ["templates", DEFAULT_RANGE],
    queryFn: () => readCatalog(api),
  });

  return (
    <section className="flex flex-col gap-8">
      <header>
        <h1 className="text-xl font-semibold">Models</h1>
        <p className="text-sm text-muted-foreground">
          The models in MLflow&apos;s registry: the champion alias says which version the detector
          should run, the challenger is the next candidate. Below, how they learn anew, whether the
          shop is drifting from what its window model learned, and what the detector did.
        </p>
      </header>

      <Part title="The registry">
        <Answer
          query={models}
          waiting="Asking MLflow…"
          words={(error) =>
            error instanceof ApiError && error.status === 503
              ? "MLflow, the model registry, cannot be reached: its versions cannot be shown. The drift chart and the detector’s events below do not need it."
              : undefined
          }
        >
          {(data) =>
            data.items.length === 0 ? (
              <p className="text-sm text-muted-foreground">
                No model is registered yet: logad registers them (ADR 0011).
              </p>
            ) : (
              data.items.map((model) => (
                <ModelCard key={model.name} model={model} templates={templates.data?.items} />
              ))
            )
          }
        </Answer>
      </Part>

      <RetrainingPart />
      <DriftPart />
      <Events />
    </section>
  );
}

function ModelCard({
  model,
  templates,
}: {
  model: Model;
  templates: readonly Template[] | undefined;
}) {
  const state = runningState(model);
  const champion = versionOf(model, "champion");
  const challenger = versionOf(model, "challenger");
  const metrics = metricsOf(model);
  const compared = comparison(model);
  const id = `model-${model.name}`;
  return (
    <section
      aria-labelledby={id}
      className="flex flex-col gap-4 rounded-xl border bg-card p-4 text-card-foreground"
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
        <h3 id={id} className="font-mono font-medium">
          {model.name}
        </h3>
        {state.level === null ? (
          <span className="text-sm text-muted-foreground">{state.label}</span>
        ) : (
          <Status level={state.level} label={state.label} className="text-sm" />
        )}
      </div>

      <dl className={FACTS}>
        <Fact term="Champion">
          {champion === undefined ? "None" : `v${champion.version}, ${titleOf(champion)}`}
        </Fact>
        <Fact term="Challenger">
          {challenger === undefined ? "None" : `v${challenger.version}, ${titleOf(challenger)}`}
        </Fact>
        <Fact term="The detector runs">
          {model.running === null
            ? "None recorded"
            : `${model.running.version === null ? "a copy from a folder" : `v${model.running.version}`}, ${tookWords(model.running.took)} ${moment(new Date(model.running.since))}`}
        </Fact>
        <Fact term="Last changed">{moment(new Date(model.updated_at))}</Fact>
      </dl>
      {model.description !== null && model.description !== "" && (
        <p className="text-sm text-muted-foreground">{model.description}</p>
      )}

      <Table
        caption={`${model.name}: its versions, the newest first`}
        head={["Version", "Title", "Registered", ...metrics.map(metricName), "Threshold"]}
      >
        {model.versions.map((v) => (
          <tr key={v.version} className="border-b align-top last:border-0">
            <td className="px-3 py-2 whitespace-nowrap">
              <span className="tabular-nums">v{v.version}</span>
              {v.aliases.map((alias) => (
                <span
                  key={alias}
                  className="ml-2 rounded-sm border px-1.5 py-0.5 text-xs text-muted-foreground"
                >
                  {alias}
                </span>
              ))}
            </td>
            <td className="px-3 py-2">{titleOf(v)}</td>
            <td className="px-3 py-2 whitespace-nowrap">{moment(new Date(v.created_at))}</td>
            {metrics.map((key) => (
              <td key={key} className="px-3 py-2 text-right tabular-nums">
                {v.metrics[key] ?? "–"}
              </td>
            ))}
            <td className="px-3 py-2 tabular-nums">
              {thresholdsOf(v).length === 0
                ? "–"
                : thresholdsOf(v).map((t) => (
                    <span key={t.service ?? "one"} className="block whitespace-nowrap">
                      {t.service === null ? t.value : `${shortName(t.service)} ${t.value}`}
                    </span>
                  ))}
            </td>
          </tr>
        ))}
      </Table>

      <details className="text-sm">
        <summary className="cursor-pointer text-muted-foreground">
          Every tag of each version
        </summary>
        <div className="mt-2 flex flex-col gap-3">
          {model.versions.map((v) => (
            <div key={v.version}>
              <p className="font-medium">v{v.version}</p>
              <dl className="grid grid-cols-[minmax(8rem,auto)_1fr] gap-x-4 gap-y-1 font-mono text-xs">
                {otherTags(v).map(([key, text]) => (
                  <div key={key} className="contents">
                    <dt className="text-muted-foreground">{key}</dt>
                    <dd className="min-w-0 wrap-break-word">{text}</dd>
                  </div>
                ))}
              </dl>
            </div>
          ))}
        </div>
      </details>

      {compared !== null && (
        <div className="flex flex-col gap-2">
          <h4 className="text-sm font-medium">
            The challenger against the champion: what promoting v{compared.challenger.version} would
            change
          </h4>
          <Table
            caption={`${model.name}: champion v${compared.champion.version} and challenger v${compared.challenger.version}`}
            head={[
              "Metric",
              `Champion v${compared.champion.version}`,
              `Challenger v${compared.challenger.version}`,
              "Difference",
            ]}
          >
            {compared.rows.map((row) => (
              <tr key={row.key} className="border-b last:border-0">
                <th scope="row" className="px-3 py-2 text-left font-normal">
                  {row.name}
                </th>
                <td className="px-3 py-2 text-right tabular-nums">{row.champion ?? "–"}</td>
                <td className="px-3 py-2 text-right tabular-nums">{row.challenger ?? "–"}</td>
                <td className="px-3 py-2 text-right tabular-nums">
                  {row.difference === null ? "–" : differenceWritten(row.difference)}
                </td>
              </tr>
            ))}
          </Table>
        </div>
      )}

      {champion !== undefined && <Unseen model={model} templates={templates} />}
    </section>
  );
}

/** The templates newer than the champion's training data: lines it has never seen. */
function Unseen({
  model,
  templates,
}: {
  model: Model;
  templates: readonly Template[] | undefined;
}) {
  const champion = versionOf(model, "champion");
  const baseline = champion === undefined ? null : baselineOf(champion);
  if (champion === undefined || baseline === null || templates === undefined) return null;
  const newer = seenSince(templates, baseline.until);
  const trained = `v${champion.version} was trained on the lines from ${moment(new Date(baseline.since))} to ${moment(new Date(baseline.until))}.`;
  return (
    <div className="flex flex-col gap-2 text-sm">
      <h4 className="font-medium">Templates newer than its training data</h4>
      {newer.length === 0 ? (
        <p className="text-muted-foreground">
          {trained} No template has appeared since: every pattern the shop writes was there when it
          learned.
        </p>
      ) : (
        <>
          <p className="text-muted-foreground">
            {trained} {newer.length === 1 ? "One template" : `${value(newer.length)} templates`}{" "}
            first appeared after that: it has never seen{" "}
            {newer.length === 1 ? "its lines, and counts them" : "their lines, and counts them"} as
            unseen.{" "}
            <Link to="/templates?sort=newest" className="underline underline-offset-4">
              The newest templates
            </Link>
          </p>
          <ul className="flex flex-col gap-1">
            {newer.map((t) => (
              <li key={t.template_id} className="flex flex-wrap gap-x-3">
                <span className="tabular-nums text-muted-foreground">
                  {moment(new Date(t.first_seen))}
                </span>
                <span className="font-mono text-xs wrap-break-word">
                  {t.template_id}: {t.template}
                </span>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function DriftPart() {
  const { api } = useApi();
  const offset = offsetMinutes();
  const [range, setRange] = useState<number>(DRIFT_DEFAULT);
  // The API's own week first: its end, the newest scored minute, is where the others end.
  const week = useQuery({
    queryKey: ["drift", "week", offset],
    queryFn: () =>
      answer(api.GET("/api/drift/scores", { params: { query: { offset_min: offset } } })),
    refetchInterval: 60_000,
  });
  const end = week.data?.until;
  const other = useQuery({
    queryKey: ["drift", range, end, offset],
    queryFn:
      range === DRIFT_DEFAULT || end === undefined
        ? skipToken
        : () =>
            answer(
              api.GET("/api/drift/scores", {
                params: { query: { ...spanTo(end, range), offset_min: offset } },
              }),
            ),
    placeholderData: keepPreviousData,
  });
  const drift = range === DRIFT_DEFAULT ? week : other;

  return (
    <Part
      title="Drift: each service's scores against its alert line"
      about="shop_windows scores each service's minutes. Here each score is divided by its threshold, so 1 is the alert line whatever the version. Only minutes outside every chaos fault's span count: they are the shop when nothing is broken on purpose. If a typical minute creeps up toward 1, the shop has drifted from what the model learned."
    >
      <div role="group" aria-label="Span of the drift charts" className="flex flex-wrap gap-1">
        {DRIFT_RANGES.map((r) => (
          <Button
            key={r.ms}
            size="sm"
            variant={range === r.ms ? "secondary" : "ghost"}
            aria-pressed={range === r.ms}
            onClick={() => setRange(r.ms)}
          >
            {r.label}
          </Button>
        ))}
      </div>
      <Answer query={drift} waiting="Reading the scores…">
        {(data) =>
          data.items.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              The detector scored nothing in this span.
            </p>
          ) : (
            <DriftCharts drift={data} busy={drift.isFetching} />
          )
        }
      </Answer>
    </Part>
  );
}

function DriftCharts({ drift, busy }: { drift: Drift; busy: boolean }) {
  const domain: [number, number] = [Date.parse(drift.since), Date.parse(drift.until)];
  const stepMs = drift.step_s * 1000;
  const reference = alertLine(drift);
  const charts: { title: string; about: string; pick: (b: SpreadBin) => number | null }[] = [
    {
      title: "A typical minute: the median",
      about: "Half of each bin's counted minutes scored less than this share of the line.",
      pick: (b) => b.median,
    },
    {
      title: "A busy minute: the 95th percentile",
      about: "One counted minute in 20 scored more. Above 1, the model alerts in normal traffic.",
      pick: (b) => b.p95,
    },
  ];
  return (
    <>
      <ul className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
        {driftTotals(drift).map((total) => (
          <li key={total.service} className="flex flex-col gap-1 rounded-xl border bg-card p-4">
            <ServiceName service={total.service} />
            <p className="text-2xl font-semibold tabular-nums">
              {value(total.alerts)}{" "}
              <span className="text-sm font-normal text-muted-foreground">
                {total.alerts === 1 ? "alert" : "alerts"} outside chaos faults
              </span>
            </p>
            <p className="text-sm text-muted-foreground">
              {`In ${value(total.minutes)} normal minutes; highest ${total.highest === null ? "–" : share(total.highest)}. ${value(total.leftOut)} minutes in a fault's span left out.`}
            </p>
          </li>
        ))}
      </ul>
      {charts.map((chart) => {
        const series = driftSeries(drift, chart.pick);
        const label = `${chart.title}, by service, as a share of the alert line`;
        return (
          <ChartFigure
            key={chart.title}
            title={chart.title}
            description={chart.about}
            busy={busy}
            chart={
              <TimeChart
                label={label}
                series={series}
                reference={reference}
                domain={domain}
                stepMs={stepMs}
                scale="ratio"
                format={share}
              />
            }
            table={
              <TimeTable
                caption={label}
                series={series}
                reference={reference}
                stepMs={stepMs}
                format={share}
              />
            }
          />
        );
      })}
    </>
  );
}

function Events() {
  const { api } = useApi();
  const pages = useInfiniteQuery({
    queryKey: ["model-events"],
    queryFn: ({ pageParam }) =>
      answer(
        api.GET("/api/model-events", {
          params: {
            query: { limit: EVENTS_PAGE, ...(pageParam === null ? {} : { cursor: pageParam }) },
          },
        }),
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next,
    refetchInterval: 30_000,
  });
  const events = pages.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <Part
      title="What happened to the models"
      about="What the detector loaded, swapped in or refused, and how each new version fared: its exam, its trial beside the champion, and what was decided. The newest first."
    >
      <Answer query={pages} waiting="Reading the models’ events…">
        {() =>
          events.length === 0 ? (
            <p className="text-sm text-muted-foreground">Nothing is recorded yet.</p>
          ) : (
            <>
              <Table
                caption="The models' events, the newest first"
                head={["When", "Model", "What happened", "Why"]}
              >
                {events.map((event) => (
                  <tr key={event.event_id} className="border-b align-top last:border-0">
                    <td className="px-3 py-2 whitespace-nowrap">{moment(new Date(event.at))}</td>
                    <td className="px-3 py-2 font-mono text-xs">{event.model}</td>
                    <td className="px-3 py-2">{eventWords(event)}</td>
                    <td className="px-3 py-2 wrap-break-word text-muted-foreground">
                      {event.detail ?? ""}
                    </td>
                  </tr>
                ))}
              </Table>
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
                  {pages.isFetchingNextPage ? "Reading…" : `The next ${EVENTS_PAGE} events`}
                </Button>
              )}
            </>
          )
        }
      </Answer>
    </Part>
  );
}
