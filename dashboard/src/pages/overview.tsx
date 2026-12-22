import { useQuery } from "@tanstack/react-query";
import { Activity, LoaderCircle, TriangleAlert } from "lucide-react";
import { Link } from "react-router";
import { ApiError, answer } from "@/api/client";
import { useApi } from "@/api/context";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";

const TIME = new Intl.DateTimeFormat(undefined, { timeStyle: "medium", dateStyle: "medium" });

/**
 * The newest minute the detector scored, service by service, and the open incident: a first
 * reading through the typed client. Task 7.2 builds the page (charts, log volume).
 */
export function Overview() {
  const { api } = useApi();
  const health = useQuery({
    queryKey: ["health"],
    queryFn: () => answer(api.GET("/api/health")),
    refetchInterval: 15_000,
  });

  if (health.isPending) {
    return (
      <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
        <LoaderCircle className="size-4 animate-spin" aria-hidden />
        Reading the latest minute…
      </p>
    );
  }
  if (health.isError) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {health.error instanceof ApiError ? health.error.message : "The API cannot be reached."}
      </p>
    );
  }

  const { minute, services, open_incident: incident } = health.data;
  return (
    <section className="flex flex-col gap-4">
      <div>
        <h1 className="text-xl font-semibold">Overview</h1>
        <p className="text-sm text-muted-foreground">
          {minute === null
            ? "The detector has not scored a minute yet."
            : `The minute from ${TIME.format(new Date(minute.start_at))}, scored ${TIME.format(new Date(minute.scored_at))}.`}
        </p>
      </div>
      {incident !== null && (
        <p role="status" className="flex items-center gap-2 text-sm">
          <TriangleAlert className="size-4 text-destructive" aria-hidden />
          <span>
            An incident is open ({incident.severity}), in {incident.services.join(", ")}.{" "}
            <Link
              to={`/incidents/${incident.incident_id}`}
              className="underline underline-offset-4"
            >
              See it
            </Link>
          </span>
        </p>
      )}
      <ul className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        {services.map((service) => (
          <li key={service.service}>
            <Card>
              <CardHeader>
                <CardTitle className="flex items-center justify-between gap-2 text-base">
                  {service.service}
                  {service.alert ? (
                    <span className="flex items-center gap-1 text-sm text-destructive">
                      <TriangleAlert className="size-4" aria-hidden />
                      Alert
                    </span>
                  ) : (
                    <span className="flex items-center gap-1 text-sm text-muted-foreground">
                      <Activity className="size-4" aria-hidden />
                      Normal
                    </span>
                  )}
                </CardTitle>
              </CardHeader>
              <CardContent className="text-sm text-muted-foreground">
                <p>
                  Score {service.score.toFixed(2)}, threshold {service.threshold.toFixed(2)}
                </p>
                <p>
                  {service.lines} lines, {service.errors} errors
                </p>
              </CardContent>
            </Card>
          </li>
        ))}
      </ul>
    </section>
  );
}
