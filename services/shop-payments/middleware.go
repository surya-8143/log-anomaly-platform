package main

import (
	"crypto/rand"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"runtime/debug"
	"strings"
	"time"

	"go.opentelemetry.io/otel/trace"
)

// maxRequestID: a caller's x-request-id is kept when it looks like one.
const maxRequestID = 128

// statusRecorder notes the status code a handler answers with.
type statusRecorder struct {
	http.ResponseWriter
	status int
}

func (r *statusRecorder) WriteHeader(status int) {
	if r.status == 0 {
		r.status = status
	}
	if status != statusClientGaveUp { // nobody to send it to
		r.ResponseWriter.WriteHeader(status)
	}
}

func (r *statusRecorder) Write(b []byte) (int, error) {
	if r.status == 0 {
		r.status = http.StatusOK
	}
	return r.ResponseWriter.Write(b)
}

// logRequests gives every request a logger with its request_id, trace_id and span_id
// (ADR 0014, ADR 0017), and writes one flat "request completed" line per request. The
// same numbers feed the request duration metric.
func (s *server) logRequests(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		started := time.Now()
		logger := s.logger.With("request_id", requestID(r))
		// The span is made by traced(), around this handler.
		if ids := trace.SpanContextFromContext(r.Context()); ids.IsValid() {
			logger = logger.With("trace_id", ids.TraceID().String(), "span_id", ids.SpanID().String())
		}
		recorder := &statusRecorder{ResponseWriter: w}
		request := r.WithContext(withLogger(r.Context(), logger))

		next.ServeHTTP(recorder, request)

		elapsed := time.Since(started)
		status := recorder.status
		if status == 0 {
			status = http.StatusOK
		}
		pattern := route(request.Pattern) // set by the router, on the request it was given
		s.metrics.observe(r.Method, pattern, status, elapsed)
		level := slog.LevelInfo
		if status >= 500 { // the shop failed; a 4xx is the caller's mistake and stays info
			level = slog.LevelError
		}
		logger.Log(request.Context(), level, "request completed",
			"method", r.Method,
			"route", nullIfEmpty(pattern),
			"status_code", status,
			"duration_ms", float64(elapsed.Microseconds())/1000,
		)
	})
}

// route is the matched pattern without its method ("/payments/{payment_id}/capture"),
// or "" when no route matched, so a million payment IDs stay one route.
func route(pattern string) string {
	if _, path, hasMethod := strings.Cut(pattern, " "); hasMethod {
		pattern = path
	}
	if pattern == "/" { // the not-found handler
		return ""
	}
	return pattern
}

// nullIfEmpty logs "" as JSON null, as the other shop services do.
func nullIfEmpty(s string) any {
	if s == "" {
		return nil
	}
	return s
}

func requestID(r *http.Request) string {
	if id := r.Header.Get("X-Request-Id"); id != "" && len(id) <= maxRequestID {
		return id
	}
	return newUUID()
}

// newUUID returns a random (version 4) UUID, the request ID format of every shop service.
func newUUID() string {
	var b [16]byte
	_, _ = rand.Read(b[:]) // crypto/rand.Read never fails (Go 1.24+)
	b[6] = b[6]&0x0f | 0x40
	b[8] = b[8]&0x3f | 0x80
	return fmt.Sprintf("%x-%x-%x-%x-%x", b[0:4], b[4:6], b[6:8], b[8:10], b[10:])
}

// recoverPanics turns a panic (a bug) into a logged error and a JSON 500.
func recoverPanics(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		defer func() {
			recovered := recover()
			if recovered == nil {
				return
			}
			if err, ok := recovered.(error); ok && errors.Is(err, http.ErrAbortHandler) {
				panic(recovered) // net/http's own way to abort a response: let it through
			}
			internalError(w, r, panicValue(recovered))
		}()
		next.ServeHTTP(w, r)
	})
}

// internalError logs a failure of the shop and answers 500. A bug (a panic) and an
// injected error fault take this same path, so they look the same from outside.
func internalError(w http.ResponseWriter, r *http.Request, err slog.Value) {
	ctx := r.Context()
	loggerFrom(ctx).ErrorContext(ctx, "unexpected error", "err", err)
	problem(w, http.StatusInternalServerError, "internal", "something went wrong")
}

// panicValue is a recovered panic in the err format, with the stack where it happened.
func panicValue(recovered any) slog.Value {
	return slog.GroupValue(
		slog.String("type", "panic"),
		slog.String("message", fmt.Sprint(recovered)),
		slog.String("stack", string(debug.Stack())),
	)
}
