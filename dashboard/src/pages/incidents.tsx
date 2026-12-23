import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { Link, useSearchParams } from "react-router";
import { answer } from "@/api/client";
import { useApi } from "@/api/context";
import { inOrder } from "@/charts/colors";
import { duration, moment, value } from "@/charts/format";
import { FOLDS, Folded } from "@/components/page-parts";
import { ServiceName } from "@/components/service-name";
import { Answer } from "@/components/states";
import { SEVERITY, Status } from "@/components/status";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import {
  ANY,
  PAGE,
  SEVERITIES,
  STATUSES,
  filterOf,
  paramsOf,
  queryOf,
  unusualFor,
  type IncidentFilter,
} from "./incidents-data";
import { shortName } from "./overview-data";

/**
 * The incidents the correlator opened (PLAN 7.2, ADR 0066), the newest first, filtered by
 * status, severity and service in the address (`/incidents?status=open`), a page at a time.
 */
export function Incidents() {
  const { api } = useApi();
  const [params, setParams] = useSearchParams();
  const filter = filterOf(params);
  const search = paramsOf(filter).toString();
  const health = useQuery({
    queryKey: ["health"],
    queryFn: () => answer(api.GET("/api/health")),
  });
  const services = inOrder([
    ...(health.data?.services.map((s) => s.service) ?? []),
    ...(filter.service === null ? [] : [filter.service]),
  ]);
  const pages = useInfiniteQuery({
    queryKey: ["incidents", "list", search],
    queryFn: ({ pageParam }) =>
      answer(api.GET("/api/incidents", { params: { query: queryOf(filter, pageParam) } })),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next,
    refetchInterval: 30_000,
  });
  const incidents = pages.data?.pages.flatMap((page) => page.items) ?? [];
  const back = `/incidents${search === "" ? "" : `?${search}`}`;

  return (
    <section className="flex flex-col gap-4">
      <header>
        <h1 className="text-xl font-semibold">Incidents</h1>
        <p className="text-sm text-muted-foreground">
          What the correlator opened from the detector&apos;s anomalies, the newest first. Each
          one&apos;s page shows its timeline, its services, and the chaos fault behind it, if any.
        </p>
      </header>

      <Filters
        filter={filter}
        services={services}
        onChange={(next) => setParams(paramsOf(next), { replace: true })}
      />

      <Answer query={pages} waiting="Reading the incidents…">
        {() =>
          incidents.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              {search === ""
                ? "No incident yet: one opens when the detector finds an anomaly."
                : "No incident matches this filter."}
            </p>
          ) : (
            <>
              <div className="@container overflow-x-auto rounded-xl border bg-card">
                <table className="w-full text-left text-sm">
                  <caption className="sr-only">Incidents, the newest first</caption>
                  <thead className="text-xs text-muted-foreground">
                    <tr className="border-b">
                      <th scope="col" className="px-3 py-2 font-normal">
                        Began
                      </th>
                      <th scope="col" className="px-3 py-2 font-normal">
                        Severity
                      </th>
                      <th scope="col" className={cn("px-3 py-2 font-normal", FOLDS)}>
                        Status
                      </th>
                      <th scope="col" className={cn("px-3 py-2 font-normal", FOLDS)}>
                        Unusual for
                      </th>
                      <th scope="col" className="px-3 py-2 font-normal">
                        Services
                      </th>
                      <th
                        scope="col"
                        className="hidden px-3 py-2 text-right font-normal @3xl:table-cell"
                      >
                        Unusual minutes
                      </th>
                      <th
                        scope="col"
                        className="hidden px-3 py-2 text-right font-normal @3xl:table-cell"
                      >
                        Unusual requests
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {incidents.map((incident) => (
                      <tr key={incident.incident_id} className="border-b last:border-0">
                        <td className="px-3 py-2 whitespace-nowrap">
                          <Link
                            to={`/incidents/${incident.incident_id}`}
                            state={{ back }}
                            className="underline underline-offset-4"
                          >
                            {moment(new Date(incident.started_at))}
                          </Link>
                          <Folded>
                            <span className="capitalize">{incident.status}</span>, unusual for{" "}
                            {duration(unusualFor(incident))}
                          </Folded>
                        </td>
                        <td className="px-3 py-2">
                          <Status
                            level={SEVERITY[incident.severity] ?? "warning"}
                            label={incident.severity}
                            className="capitalize"
                          />
                        </td>
                        <td className={cn("px-3 py-2 capitalize", FOLDS)}>{incident.status}</td>
                        <td className={cn("px-3 py-2 whitespace-nowrap tabular-nums", FOLDS)}>
                          {duration(unusualFor(incident))}
                        </td>
                        <td className="px-3 py-2">
                          <span className="flex flex-wrap gap-x-3 gap-y-1">
                            {incident.services.map((service) => (
                              <ServiceName key={service} service={service} />
                            ))}
                          </span>
                        </td>
                        <td className="hidden px-3 py-2 text-right tabular-nums @3xl:table-cell">
                          {value(incident.windows)}
                        </td>
                        <td className="hidden px-3 py-2 text-right tabular-nums @3xl:table-cell">
                          {value(incident.traces)}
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
                  {pages.isFetchingNextPage ? "Reading…" : `The next ${PAGE} incidents`}
                </Button>
              )}
            </>
          )
        }
      </Answer>
    </section>
  );
}

function Filters({
  filter,
  services,
  onChange,
}: {
  filter: IncidentFilter;
  services: string[];
  onChange: (filter: IncidentFilter) => void;
}) {
  return (
    <div className="flex flex-wrap items-center gap-x-6 gap-y-2">
      <div role="group" aria-label="Status" className="flex flex-wrap gap-1">
        {[null, ...STATUSES].map((status) => (
          <Button
            key={status ?? "any"}
            size="sm"
            variant={filter.status === status ? "secondary" : "ghost"}
            aria-pressed={filter.status === status}
            onClick={() => onChange({ ...filter, status })}
            className={status === null ? undefined : "capitalize"}
          >
            {status ?? "Any status"}
          </Button>
        ))}
      </div>
      <div role="group" aria-label="Severity" className="flex flex-wrap gap-1">
        {[null, ...SEVERITIES].map((severity) => (
          <Button
            key={severity ?? "any"}
            size="sm"
            variant={filter.severity === severity ? "secondary" : "ghost"}
            aria-pressed={filter.severity === severity}
            onClick={() => onChange({ ...filter, severity })}
            className={severity === null ? undefined : "capitalize"}
          >
            {severity ?? "Any severity"}
          </Button>
        ))}
      </div>
      <div role="group" aria-label="Service" className="flex flex-wrap gap-1">
        {[null, ...services].map((service) => (
          <Button
            key={service ?? "any"}
            size="sm"
            variant={filter.service === service ? "secondary" : "ghost"}
            aria-pressed={filter.service === service}
            onClick={() => onChange({ ...filter, service })}
          >
            {service === null ? "All services" : shortName(service)}
          </Button>
        ))}
      </div>
      {(filter.status !== null || filter.severity !== null || filter.service !== null) && (
        <Button size="sm" variant="link" onClick={() => onChange(ANY)}>
          Show all
        </Button>
      )}
    </div>
  );
}
