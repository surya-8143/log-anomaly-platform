package main

import (
	"io"
	"net/http"
	"regexp"
	"strings"
	"testing"

	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
	"go.opentelemetry.io/otel/trace"
)

// A traceparent header as shop-orders sends it: version, trace ID, parent span ID, flags.
const (
	callerTrace       = "4bf92f3577b34da6a3ce929d0e0e4736"
	callerSpan        = "00f067aa0ba902b7"
	callerTraceparent = "00-" + callerTrace + "-" + callerSpan + "-01"
)

var (
	traceID = regexp.MustCompile(`^[0-9a-f]{32}$`)
	spanID  = regexp.MustCompile(`^[0-9a-f]{16}$`)
)

func TestRequestLinesContinueTheCallersTrace(t *testing.T) {
	shop := newTestShop(t, testConfig(), always(0.5))

	shop.call("POST", "/payments/authorize", validAuthorization, "Traceparent", callerTraceparent)

	authorized := shop.logs.line(t, map[string]any{"msg": "payment authorized"})
	completed := shop.logs.line(t, map[string]any{"msg": "request completed"})
	for _, line := range []map[string]any{authorized, completed} {
		if line["trace_id"] != callerTrace {
			t.Errorf("%s: trace_id = %v, want the caller's %s", line["msg"], line["trace_id"], callerTrace)
		}
	}
	span, _ := completed["span_id"].(string)
	if !spanID.MatchString(span) || span == callerSpan {
		t.Errorf("span_id = %q, want this service's own span, not the caller's", span)
	}
	if authorized["span_id"] != span {
		t.Errorf("the request's lines have different span IDs: %v and %v", authorized["span_id"], span)
	}
}

func TestEachRequestWithoutTraceparentStartsATrace(t *testing.T) {
	tests := []struct {
		name        string
		traceparent string
	}{
		{"no header", ""},
		{"a header that is not valid", "00-not-a-trace-01"},
		{"an all-zero trace ID", "00-00000000000000000000000000000000-" + callerSpan + "-01"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			shop := newTestShop(t, testConfig(), always(0.5))

			shop.call("GET", "/healthz", "", "Traceparent", tt.traceparent)
			shop.call("GET", "/healthz", "", "Traceparent", tt.traceparent)

			var traces []string
			for _, line := range shop.logs.atLeast(t, 2) {
				id, _ := line["trace_id"].(string)
				if !traceID.MatchString(id) || id == strings.Repeat("0", 32) {
					t.Fatalf("trace_id = %q, want a new random ID", id)
				}
				traces = append(traces, id)
			}
			if len(traces) != 2 || traces[0] == traces[1] {
				t.Errorf("traces = %v, want two different ones", traces)
			}
		})
	}
}

func TestSpansAreNamedAfterTheRoute(t *testing.T) {
	recorder := tracetest.NewSpanRecorder()
	shop := newTestShop(t, testConfig(), always(0.5), func(s *server) {
		s.tracing = sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(recorder))
	})
	id := shop.authorize()

	shop.call("POST", "/payments/"+id+"/capture", "", "Traceparent", callerTraceparent)
	shop.call("GET", "/basket", "")

	var spans []sdktrace.ReadOnlySpan
	eventually(t, "3 ended spans", func() bool {
		spans = recorder.Ended()
		return len(spans) >= 3
	})
	capture := spans[1]
	if capture.Name() != "POST /payments/{payment_id}/capture" || capture.SpanKind() != trace.SpanKindServer {
		t.Errorf("span = %q (%v), want a server span named after the route", capture.Name(), capture.SpanKind())
	}
	if capture.Parent().SpanID().String() != callerSpan || !capture.Parent().IsRemote() {
		t.Errorf("parent = %v, want the caller's span", capture.Parent().SpanID())
	}
	if name := spans[2].Name(); name != "GET /" { // the not-found handler's catch-all pattern
		t.Errorf("span for an unknown route = %q, want GET /", name)
	}
}

func TestMetricsCountRequestsByRoute(t *testing.T) {
	shop := newTestShop(t, testConfig(), always(0.5))
	id := shop.authorize()
	shop.call("POST", "/payments/"+id+"/capture", "")
	shop.call("POST", "/payments/"+id+"/capture", "")
	shop.call("GET", "/basket", "")
	shop.call("BREW", "/payments/authorize", "")
	shop.logs.atLeast(t, 5) // each request is counted just before it is logged
	shop.metricsText()      // a scrape is neither counted nor logged: the next one shows it

	body := shop.metricsText()

	const histogram = "http_server_request_duration_seconds"
	for _, want := range []string{
		histogram + `_count{method="POST",route="/payments/authorize",status_code="201"} 1`,
		histogram + `_count{method="POST",route="/payments/{payment_id}/capture",status_code="200"} 2`,
		histogram + `_count{method="GET",route="",status_code="404"} 1`,
		histogram + `_count{method="_OTHER",route="",status_code="404"} 1`,
		histogram + `_bucket{method="POST",route="/payments/authorize",status_code="201",le="0.005"}`,
		"go_goroutines ",
	} {
		if !strings.Contains(body, want) {
			t.Errorf("/metrics has no line starting %q", want)
		}
	}
	if strings.Contains(body, `route="/metrics"`) {
		t.Error("scrapes of /metrics were counted")
	}
	for _, line := range shop.logs.lines(t) {
		if line["route"] == metricsPath {
			t.Error("a scrape of /metrics was logged")
		}
	}
}

// metricsText scrapes /metrics as Prometheus does.
func (s *testShop) metricsText() string {
	s.t.Helper()
	request, err := http.NewRequestWithContext(s.t.Context(), "GET", s.url+metricsPath, nil)
	if err != nil {
		s.t.Fatal(err)
	}
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		s.t.Fatal(err)
	}
	defer func() { _ = response.Body.Close() }()
	if !strings.HasPrefix(response.Header.Get("Content-Type"), "text/plain") {
		s.t.Errorf("Content-Type = %q, want Prometheus text", response.Header.Get("Content-Type"))
	}
	body, err := io.ReadAll(response.Body)
	if err != nil {
		s.t.Fatal(err)
	}
	return string(body)
}
