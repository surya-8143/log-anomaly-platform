import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { GraduationCap } from "lucide-react";
import { answer } from "@/api/client";
import { useApi, useUser } from "@/api/context";
import { duration, moment } from "@/charts/format";
import { FOLDS, Folded, Part, Table } from "@/components/page-parts";
import { cn } from "@/lib/utils";
import { Answer, Refused } from "@/components/states";
import { Status } from "@/components/status";
import { Button } from "@/components/ui/button";
import {
  RUNS_PAGE,
  askedByWords,
  atWork,
  retrainingState,
  runsEvery,
  type Retraining,
  type RetrainingRequest,
} from "./models-data";

/**
 * How the models learn anew (ADR 0108): every retraining, who asked for it and what came of
 * it, and for the admin a button that asks for one. The API only writes the request down: a
 * job in the cluster, or somebody at a keyboard, does the work.
 */
export function RetrainingPart() {
  const { api } = useApi();
  const user = useUser();
  const client = useQueryClient();
  const pages = useInfiniteQuery({
    queryKey: ["retrainings"],
    queryFn: ({ pageParam }) =>
      answer(
        api.GET("/api/retrainings", {
          params: {
            query: { limit: RUNS_PAGE, ...(pageParam === null ? {} : { cursor: pageParam }) },
          },
        }),
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next,
    refetchInterval: (q) => runsEvery(q.state.data?.pages[0]),
  });
  const ask = useMutation({
    mutationFn: () => answer(api.POST("/api/retrainings")),
    onSettled: () => client.invalidateQueries({ queryKey: ["retrainings"] }),
  });

  return (
    <Part
      title="Retraining"
      about="Once a week both models learn the shop's traffic anew, from the last four weeks. A new version has to beat the champion in an exam. Then it runs beside it for a day, alerting nobody, and takes over only if it did no worse."
    >
      <Answer query={pages} waiting="Reading the retrainings…">
        {(data) => {
          const runs = data.pages.flatMap((page) => page.items);
          const newest = data.pages[0];
          const waiting = newest?.waiting ?? null;
          return (
            <>
              {user?.role === "admin" && (
                <Button
                  size="sm"
                  variant="outline"
                  className="w-fit"
                  disabled={ask.isPending || waiting !== null || atWork(newest) !== undefined}
                  onClick={() => ask.mutate()}
                >
                  <GraduationCap aria-hidden /> Retrain now
                </Button>
              )}
              {ask.isError && <Refused error={ask.error} />}
              {waiting !== null && <Waits request={waiting} />}
              {runs.length === 0 ? (
                <p className="text-sm text-muted-foreground">No retraining has run yet.</p>
              ) : (
                <Table
                  caption="The retrainings, the newest first"
                  head={["When", "Asked for by", "Took", "What came of it"]}
                  folded={[1, 2]}
                >
                  {runs.map((run) => (
                    <Row key={run.run_id} run={run} />
                  ))}
                </Table>
              )}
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
                  {pages.isFetchingNextPage ? "Reading…" : `The next ${RUNS_PAGE} retrainings`}
                </Button>
              )}
            </>
          );
        }}
      </Answer>
    </Part>
  );
}

function Waits({ request }: { request: RetrainingRequest }) {
  return (
    <p role="status" className="text-sm">
      Asked for {moment(new Date(request.at))}, and not begun yet.{" "}
      <span className="text-muted-foreground">
        In the cluster a job looks for requests every five minutes. On a laptop,{" "}
        <code className="font-mono text-xs">task ml:retrain</code> does it.
      </span>
    </p>
  );
}

function Row({ run }: { run: Retraining }) {
  const by = askedByWords(run.asked_by);
  const took =
    run.ended_at === null ? null : duration(Date.parse(run.ended_at) - Date.parse(run.started_at));
  return (
    <tr className="border-b align-top last:border-0">
      <td className="px-3 py-2 @lg:whitespace-nowrap">
        {moment(new Date(run.started_at))}
        <Folded>{took === null ? by : `${by}, ${took}`}</Folded>
      </td>
      <td className={cn("px-3 py-2 whitespace-nowrap", FOLDS)}>{by}</td>
      <td className={cn("px-3 py-2 whitespace-nowrap tabular-nums", FOLDS)}>{took ?? "–"}</td>
      <td className="px-3 py-2">
        <div className="flex flex-col gap-1">
          {retrainingState(run).map((line) => (
            <div key={line.label}>
              {line.level === null ? line.label : <Status level={line.level} label={line.label} />}
              {line.why !== null && (
                <p className="wrap-break-word text-muted-foreground">{line.why}</p>
              )}
            </div>
          ))}
          {run.status === "trained" && run.detail !== null && (
            <p className="text-xs text-muted-foreground">{run.detail}</p>
          )}
        </div>
      </td>
    </tr>
  );
}
