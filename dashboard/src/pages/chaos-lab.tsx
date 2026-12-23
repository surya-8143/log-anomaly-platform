import { skipToken, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { LoaderCircle, Play, Square, X } from "lucide-react";
import { useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router";
import { ApiError, answer } from "@/api/client";
import { useApi, useUser } from "@/api/context";
import { ChartFigure } from "@/charts/chart-figure";
import { duration, moment, precise, value } from "@/charts/format";
import { spanOf } from "@/charts/timeline";
import { TimelineChart, TimelineTable } from "@/charts/timeline-chart";
import { LiveState } from "@/components/live-state";
import { Fact, Part, Table } from "@/components/page-parts";
import { Refused, Waiting } from "@/components/states";
import { SEVERITY, Status } from "@/components/status";
import { Button } from "@/components/ui/button";
import { useLive } from "@/live/use-live";
import {
  MAX_SIGNS,
  RECENT,
  VERDICTS,
  clockOffset,
  elapsed,
  faultParam,
  inPlace,
  keepLive,
  labLanes,
  lasted,
  later,
  liveSignOf,
  pollEvery,
  signOf,
  signsIn,
  startBlocked,
  stopwatchOf,
  stretchOf,
  stretchWords,
  titleOf,
  verdictWords,
  type Fault,
  type FaultDetail,
  type Scenario,
  type Sign,
  type Stretch,
} from "./chaos-lab-data";
import { startedBy } from "./incidents-data";

/**
 * The Chaos Lab (PLAN 7.2, ADR 0068): start one of chaos-controller's faults, then watch
 * the platform notice it. The watched fault is in the address (`?fault=12`); while it is
 * watched it is read again every few seconds, and at once when the live feed says the
 * detector judged another minute or an incident changed. A stopwatch runs from the
 * injection until an incident takes a sign of it: the time to detect.
 */
export function ChaosLab() {
  const { api } = useApi();
  const [params, setParams] = useSearchParams();
  const watched = faultParam(params);
  const faults = useQuery({
    queryKey: ["chaos", "faults"],
    queryFn: () => answer(api.GET("/api/chaos/faults", { params: { query: { limit: RECENT } } })),
    refetchInterval: (q) => (inPlace(q.state.data?.items ?? []) === null ? 60_000 : 5_000),
  });
  const recent = faults.data?.items ?? [];
  const running = inPlace(recent);

  return (
    <section className="flex flex-col gap-6">
      <header className="flex flex-col gap-1">
        <h1 className="text-xl font-semibold">Chaos Lab</h1>
        <p className="text-sm text-muted-foreground">
          Break the shop on purpose, then watch the platform notice: the detector finds the
          fault&apos;s signs in the logs, and the correlator opens an incident from them.
        </p>
      </header>

      {watched === null ? (
        running !== null && (
          <p className="text-sm">
            Fault {running.id} ({titleOf(running.scenario)}) is in place now.{" "}
            <Link to={`?fault=${running.id}`} className="underline underline-offset-4">
              Watch it
            </Link>
          </p>
        )
      ) : (
        <Watch key={watched} faultId={watched} onClose={() => setParams({})} />
      )}

      <Start faults={recent} onStarted={(fault) => setParams({ fault: String(fault.id) })} />

      <Part title="Recent faults" about={`The newest ${RECENT}, from chaos-controller's records.`}>
        {faults.isPending ? (
          <Waiting>Reading the faults…</Waiting>
        ) : faults.isError ? (
          <Refused error={faults.error} />
        ) : recent.length === 0 ? (
          <p className="text-sm text-muted-foreground">No fault yet: start one above.</p>
        ) : (
          <RecentFaults faults={recent} watched={watched} />
        )}
      </Part>
    </section>
  );
}

// ------------------------------------------------------------------ starting one
function Start({
  faults,
  onStarted,
}: {
  faults: readonly Fault[];
  onStarted: (fault: Fault) => void;
}) {
  const { api } = useApi();
  const client = useQueryClient();
  const scenarios = useQuery({
    queryKey: ["chaos", "scenarios"],
    queryFn: () => answer(api.GET("/api/chaos/scenarios")),
    retry: (count, error) => !(error instanceof ApiError && error.status === 503) && count < 3,
  });
  const waiting = scenarios.data?.next_start_at != null;
  const now = useNow(waiting ? 1_000 : null);
  const blocked = startBlocked(scenarios.data, faults, now);
  const start = useMutation({
    mutationFn: (scenario: string) => answer(api.POST("/api/chaos/faults", { body: { scenario } })),
    onSuccess: onStarted,
    onSettled: () => client.invalidateQueries({ queryKey: ["chaos"] }),
  });

  // When the demo's wait is over, ask again: the API says whether one may start.
  const next = scenarios.data?.next_start_at ?? null;
  const over = next !== null && Date.parse(next) <= now;
  const { refetch } = scenarios;
  useEffect(() => {
    if (over) void refetch();
  }, [over, refetch]);

  return (
    <Part
      title="Start a fault"
      about="Each scenario breaks one part of the shop for its own length, then heals it."
    >
      {scenarios.isPending ? (
        <Waiting>Reading the scenarios…</Waiting>
      ) : scenarios.isError ? (
        scenarios.error instanceof ApiError && scenarios.error.status === 503 ? (
          <p role="alert" className="text-sm text-destructive">
            chaos-controller cannot be reached: no fault can be started now.
          </p>
        ) : (
          <Refused error={scenarios.error} />
        )
      ) : (
        <>
          <ul className="grid grid-cols-[repeat(auto-fill,minmax(16rem,1fr))] gap-3">
            {scenarios.data.items.map((scenario) => (
              <ScenarioCard
                key={scenario.name}
                scenario={scenario}
                disabled={blocked !== null || start.isPending}
                starting={start.isPending && start.variables === scenario.name}
                onStart={() => start.mutate(scenario.name)}
              />
            ))}
          </ul>
          <div role="status" className="text-sm">
            {start.isError ? (
              <Refused error={start.error} />
            ) : blocked !== null ? (
              <p className="text-muted-foreground">{blocked}</p>
            ) : null}
          </div>
        </>
      )}
    </Part>
  );
}

function ScenarioCard({
  scenario,
  disabled,
  starting,
  onStart,
}: {
  scenario: Scenario;
  disabled: boolean;
  starting: boolean;
  onStart: () => void;
}) {
  return (
    <li className="flex flex-col gap-3 rounded-xl border bg-card p-4">
      <div className="flex flex-col gap-1">
        <p className="font-medium">{titleOf(scenario.name)}</p>
        <p className="text-sm">{scenario.description}</p>
        <p className="text-xs text-muted-foreground">
          <span className="font-mono">{scenario.name}</span> on {scenario.target}, for{" "}
          {duration(scenario.duration_s * 1_000)}
        </p>
      </div>
      <Button
        size="sm"
        variant="outline"
        className="mt-auto w-fit"
        disabled={disabled}
        onClick={onStart}
        aria-label={`Start ${titleOf(scenario.name)}`}
      >
        {starting ? <LoaderCircle className="animate-spin" aria-hidden /> : <Play aria-hidden />}
        Start
      </Button>
    </li>
  );
}

// ------------------------------------------------------------------ watching one
function Watch({ faultId, onClose }: { faultId: number; onClose: () => void }) {
  const { api } = useApi();
  const user = useUser();
  const client = useQueryClient();
  const query = useQuery({
    queryKey: ["chaos", "fault", faultId],
    queryFn: () =>
      answer(api.GET("/api/chaos/faults/{fault_id}", { params: { path: { fault_id: faultId } } })),
    refetchInterval: (q) => pollEvery(q.state.data),
    retry: (count, error) => !(error instanceof ApiError && error.status === 404) && count < 3,
  });
  const detail = query.data;
  const stretch = detail === undefined ? null : stretchOf(detail);
  const read = useQuery({
    queryKey: ["chaos", "signs", faultId, stretch?.since, stretch?.until],
    queryFn:
      stretch === null
        ? skipToken
        : () =>
            answer(
              api.GET("/api/anomalies", {
                params: {
                  query: {
                    since: new Date(stretch.since).toISOString(),
                    until: stretch.until === null ? null : new Date(stretch.until).toISOString(),
                    limit: MAX_SIGNS,
                  },
                },
              }),
            ),
  });
  const [live, setLive] = useState<Sign[]>([]);
  const [judged, setJudged] = useState<string | null>(null);
  const { refetch } = query;
  const status = useLive(
    { anomalies: {}, incidents: {} },
    (frame) => {
      if (frame.type === "anomaly") setLive((kept) => keepLive(kept, liveSignOf(frame.data)));
      else if (frame.type === "judged") {
        setJudged(frame.data.judged_until);
        void refetch();
      } else if (frame.type === "incident") void refetch();
      else if (frame.type === "missed") {
        // The page fell behind the feed: read again what it may have missed.
        void refetch();
        void client.invalidateQueries({ queryKey: ["chaos", "signs", faultId] });
      }
    },
    (again) => {
      if (!again) return;
      void refetch();
      void client.invalidateQueries({ queryKey: ["chaos", "signs", faultId] });
    },
  );
  const stop = useMutation({
    mutationFn: () =>
      answer(
        api.POST("/api/chaos/faults/{fault_id}/stop", { params: { path: { fault_id: faultId } } }),
      ),
    onSettled: () => client.invalidateQueries({ queryKey: ["chaos"] }),
  });

  return (
    <section
      aria-labelledby="watched"
      className="flex flex-col gap-4 rounded-xl border bg-card p-4 text-card-foreground"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex flex-col gap-1">
          <h2 id="watched" className="font-medium">
            Fault {faultId}
            {detail !== undefined && `: ${titleOf(detail.scenario)}`}
          </h2>
          {detail !== undefined && (
            <p className="text-sm text-muted-foreground">
              <span className="font-mono">{detail.scenario}</span> on {detail.target}
            </p>
          )}
        </div>
        <div className="flex items-center gap-3">
          <LiveState status={status} />
          {user?.role === "admin" &&
            detail !== undefined &&
            (detail.status === "starting" || detail.status === "running") && (
              <Button
                size="sm"
                variant="outline"
                disabled={stop.isPending}
                onClick={() => stop.mutate()}
              >
                <Square aria-hidden /> Heal it now
              </Button>
            )}
          <Button size="icon-sm" variant="ghost" onClick={onClose} aria-label="Stop watching">
            <X aria-hidden />
          </Button>
        </div>
      </div>
      {stop.isError && <Refused error={stop.error} />}
      {query.isPending ? (
        <Waiting>Reading the fault…</Waiting>
      ) : query.isError ? (
        query.error instanceof ApiError && query.error.status === 404 ? (
          <p role="alert" className="text-sm text-destructive">
            No fault has the ID {faultId}.
          </p>
        ) : (
          <Refused error={query.error} />
        )
      ) : (
        <Watched
          detail={query.data}
          receivedAt={query.dataUpdatedAt}
          stretch={stretch}
          signs={
            stretch === null ? [] : signsIn((read.data?.items ?? []).map(signOf), live, stretch)
          }
          more={read.data?.next != null}
          judgedUntil={later(query.data.judged_until, judged)}
        />
      )}
    </section>
  );
}

function Watched({
  detail,
  receivedAt,
  stretch,
  signs,
  more,
  judgedUntil,
}: {
  detail: FaultDetail;
  receivedAt: number;
  stretch: Stretch | null;
  signs: readonly Sign[];
  more: boolean;
  judgedUntil: string | null;
}) {
  const offset = clockOffset(detail.checked_at, receivedAt);
  const verdict = VERDICTS[detail.verdict];
  const lanes = labLanes(detail, signs, judgedUntil, receivedAt + offset);
  const domain = spanOf(lanes);
  const label =
    "The fault, how far the detector has judged, each service's anomalies, and the incidents";
  return (
    <>
      <div className="flex flex-wrap items-end gap-x-10 gap-y-3">
        <Stopwatch detail={detail} offset={offset} />
        <div role="status" className="flex max-w-prose flex-col gap-1">
          {verdict.level === null ? (
            <span className="inline-flex items-center gap-1.5 font-medium">
              <LoaderCircle className="size-4 animate-spin text-muted-foreground" aria-hidden />
              {verdict.label}
            </span>
          ) : (
            <Status level={verdict.level} label={verdict.label} className="font-medium" />
          )}
          <p className="text-sm text-muted-foreground">{verdictWords(detail, judgedUntil)}</p>
        </div>
      </div>

      <dl className="grid grid-cols-[repeat(auto-fill,minmax(11rem,1fr))] gap-x-6 gap-y-3 text-sm">
        <Fact term="Asked for">{moment(new Date(detail.requested_at))}</Fact>
        <Fact term="Injected">
          {detail.started_at === null ? "Not yet" : precise(new Date(detail.started_at))}
        </Fact>
        <Fact term="Healed">
          {detail.ended_at === null
            ? detail.planned_end === null
              ? "Not yet"
              : `Due ${precise(new Date(detail.planned_end))}`
            : precise(new Date(detail.ended_at))}
        </Fact>
        <Fact term="Its signs count until">
          {detail.until === null ? "2 min after it is healed" : precise(new Date(detail.until))}
        </Fact>
        <Fact term="Status">
          <span className="capitalize">{detail.status}</span>
        </Fact>
        <Fact term="Started by">{startedBy(detail)}</Fact>
        <Fact term="Service-minutes scored in its span">{value(detail.judged_minutes)}</Fact>
      </dl>

      {domain !== null && (
        <ChartFigure
          title="What the platform saw"
          description={`The fault (hatched: the 2 minutes after it was healed, when its signs still count), how far the detector has judged, each service's unusual minutes (bars) and requests (dots) ${stretch === null ? "" : stretchWords(stretch)}${more ? ` (the newest ${MAX_SIGNS} read, then those the live feed sent)` : ""}, and when each incident took its first sign (diamonds).`}
          chart={<TimelineChart label={label} lanes={lanes} domain={domain} />}
          table={<TimelineTable caption={label} lanes={lanes} />}
        />
      )}

      <Part
        title="Incidents that took a sign of it"
        about="An incident's anomaly is a sign of the fault when its lines' time meets the fault's span: from its injection to 2 minutes after it was healed."
      >
        {detail.incidents.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            {detail.verdict === "starting" || detail.verdict === "watching" ? "None yet." : "None."}
          </p>
        ) : (
          <Table head={["Incident", "Severity", "Status", "Signs", "First taken", "After"]}>
            {detail.incidents.map((took) => (
              <tr key={took.incident_id} className="border-b last:border-0">
                <td className="px-3 py-2 font-mono text-xs">
                  <Link
                    to={`/incidents/${took.incident_id}`}
                    className="underline underline-offset-4"
                  >
                    {took.incident_id.slice(0, 8)}
                  </Link>
                </td>
                <td className="px-3 py-2">
                  <Status
                    level={SEVERITY[took.severity] ?? "warning"}
                    label={took.severity}
                    className="capitalize"
                  />
                </td>
                <td className="px-3 py-2 capitalize">{took.status}</td>
                <td className="px-3 py-2 tabular-nums">{took.signals}</td>
                <td className="px-3 py-2 tabular-nums">
                  {precise(new Date(took.first_joined_at))}
                </td>
                <td className="px-3 py-2 whitespace-nowrap tabular-nums">
                  {detail.started_at === null
                    ? "–"
                    : duration(Date.parse(took.first_joined_at) - Date.parse(detail.started_at))}
                </td>
              </tr>
            ))}
          </Table>
        )}
      </Part>
    </>
  );
}

function Stopwatch({ detail, offset }: { detail: FaultDetail; offset: number }) {
  const watch = stopwatchOf(detail);
  const now = useNow(watch.state === "running" ? 100 : null);
  const [reading, about] =
    watch.state === "running"
      ? [duration(elapsed(watch.since, now, offset)), "since the injection"]
      : watch.state === "stopped"
        ? [duration(watch.ms), "to detect it"]
        : watch.state === "none"
          ? ["–", watch.why]
          : ["0 s", "waiting for the injection"];
  return (
    <div className="flex flex-col">
      <span className="text-3xl font-semibold tabular-nums">{reading}</span>
      <span className="text-sm text-muted-foreground">{about}</span>
    </div>
  );
}

// ------------------------------------------------------------------ the recent faults
function RecentFaults({ faults, watched }: { faults: readonly Fault[]; watched: number | null }) {
  return (
    <Table head={["Fault", "Scenario", "Started", "In place for", "Status", "Started by", ""]}>
      {faults.map((fault) => (
        <tr
          key={fault.id}
          className="border-b last:border-0"
          aria-current={fault.id === watched ? "true" : undefined}
        >
          <td className="px-3 py-2 tabular-nums">{fault.id}</td>
          <td className="px-3 py-2">{titleOf(fault.scenario)}</td>
          <td className="px-3 py-2 whitespace-nowrap">{moment(new Date(fault.requested_at))}</td>
          <td className="px-3 py-2 whitespace-nowrap">{lasted(fault)}</td>
          <td className="px-3 py-2 capitalize">{fault.status}</td>
          <td className="px-3 py-2">{startedBy(fault)}</td>
          <td className="px-3 py-2">
            {fault.id === watched ? (
              <span className="text-muted-foreground">Watching</span>
            ) : (
              <Link to={`?fault=${fault.id}`} className="underline underline-offset-4">
                Watch
              </Link>
            )}
          </td>
        </tr>
      ))}
    </Table>
  );
}

/** The page's clock, read again every `every` ms; not read again while `every` is null. */
function useNow(every: number | null): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (every === null) return;
    const timer = setInterval(() => setNow(Date.now()), every);
    return () => clearInterval(timer);
  }, [every]);
  return now;
}
