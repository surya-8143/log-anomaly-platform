package main

// Traces and metrics (ADR 0017).
//
// Traces: otelhttp continues the caller's W3C trace (the traceparent header) or starts a
// new one, with a server span for each request. Spans are not exported yet. Their IDs go
// into the request's log lines (trace_id, span_id), where the detector groups one
// request's lines across services.
//
// Metrics: GET /metrics, in the Prometheus text format. One histogram gives rate, errors
// and duration (RED) per method, route and status code, with the same name and labels in
// every shop service; Go runtime and process metrics come with it.

import (
	"net/http"
	"strconv"
	"time"

	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/collectors"
	"github.com/prometheus/client_golang/prometheus/promhttp"
	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/propagation"
	sdkresource "go.opentelemetry.io/otel/sdk/resource"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/trace"
)

// metricsPath is where Prometheus scrapes. Its requests are not logged, traced or counted:
// they are the monitoring looking at the shop, not the shop's traffic.
const metricsPath = "/metrics"

// newTracerProvider makes trace and span IDs. Without an exporter, spans end in memory.
func newTracerProvider() *sdktrace.TracerProvider {
	return sdktrace.NewTracerProvider(
		sdktrace.WithResource(sdkresource.NewSchemaless(attribute.String("service.name", service))),
	)
}

// traced runs each request inside a server span, a child of the caller's span when the
// request has a traceparent header. The router must be wrapped in otelhttp.RouteMiddleware,
// which names the span after the matched route ("POST /payments/{payment_id}/capture").
func traced(next http.Handler, provider trace.TracerProvider) http.Handler {
	return otelhttp.NewHandler(next, service,
		otelhttp.WithTracerProvider(provider),
		otelhttp.WithPropagators(propagation.TraceContext{}),
		otelhttp.WithRouteTracking(),
	)
}

// metrics is the service's Prometheus registry.
type metrics struct {
	registry *prometheus.Registry
	duration *prometheus.HistogramVec
}

func newMetrics() *metrics {
	duration := prometheus.NewHistogramVec(prometheus.HistogramOpts{
		Name: "http_server_request_duration_seconds",
		Help: "Time to answer a request, by method, route and status code.",
		// 5 ms to 10 s, the same buckets in every shop service.
		Buckets: prometheus.DefBuckets,
	}, []string{"method", "route", "status_code"})
	registry := prometheus.NewRegistry()
	registry.MustRegister(
		duration,
		collectors.NewGoCollector(),
		collectors.NewProcessCollector(collectors.ProcessCollectorOpts{}),
	)
	return &metrics{registry: registry, duration: duration}
}

// observe counts one answered request. route is "" when no route matched.
func (m *metrics) observe(method, route string, status int, elapsed time.Duration) {
	m.duration.WithLabelValues(metricMethod(method), route, strconv.Itoa(status)).
		Observe(elapsed.Seconds())
}

func (m *metrics) handler() http.Handler {
	return promhttp.HandlerFor(m.registry, promhttp.HandlerOpts{})
}

// standardMethods: any other method is counted as _OTHER, so that made-up methods cannot
// create new time series (the name OpenTelemetry uses for the same purpose).
var standardMethods = map[string]bool{
	http.MethodGet: true, http.MethodHead: true, http.MethodPost: true, http.MethodPut: true,
	http.MethodPatch: true, http.MethodDelete: true, http.MethodOptions: true,
	http.MethodConnect: true, http.MethodTrace: true,
}

func metricMethod(method string) string {
	if standardMethods[method] {
		return method
	}
	return "_OTHER"
}
