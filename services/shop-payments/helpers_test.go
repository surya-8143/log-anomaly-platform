package main

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"
)

// logBuffer collects log lines written by the server's goroutines.
type logBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (b *logBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

// lines returns every line written so far, parsed.
func (b *logBuffer) lines(t *testing.T) []map[string]any {
	t.Helper()
	b.mu.Lock()
	text := b.buf.String()
	b.mu.Unlock()
	var lines []map[string]any
	for _, raw := range strings.Split(strings.TrimSpace(text), "\n") {
		if raw == "" {
			continue
		}
		var line map[string]any
		if err := json.Unmarshal([]byte(raw), &line); err != nil {
			t.Fatalf("log line is not JSON: %q", raw)
		}
		lines = append(lines, line)
	}
	return lines
}

// line waits up to 2 s for the first line with these fields, as the request log line
// can be written a moment after the answer.
func (b *logBuffer) line(t *testing.T, match map[string]any) map[string]any {
	t.Helper()
	deadline := time.Now().Add(2 * time.Second)
	for {
		for _, line := range b.lines(t) {
			if matches(line, match) {
				return line
			}
		}
		if time.Now().After(deadline) {
			t.Fatalf("no log line with %v in %v", match, b.lines(t))
		}
		time.Sleep(10 * time.Millisecond)
	}
}

// atLeast waits up to 2 s until n lines have been written, and returns them.
func (b *logBuffer) atLeast(t *testing.T, n int) []map[string]any {
	t.Helper()
	var lines []map[string]any
	eventually(t, fmt.Sprintf("%d log lines", n), func() bool {
		lines = b.lines(t)
		return len(lines) >= n
	})
	return lines
}

// eventually waits up to 2 s for done to be true. A request's log line, metric and span
// are finished a moment after its answer is sent.
func eventually(t *testing.T, what string, done func() bool) {
	t.Helper()
	deadline := time.Now().Add(2 * time.Second)
	for !done() {
		if time.Now().After(deadline) {
			t.Fatalf("timed out waiting for %s", what)
		}
		time.Sleep(10 * time.Millisecond)
	}
}

func matches(line, match map[string]any) bool {
	for key, want := range match {
		if got, ok := line[key]; !ok || got != want {
			return false
		}
	}
	return true
}

// testShop is shop-payments on a free local port, logging into memory.
type testShop struct {
	t      *testing.T
	url    string
	logs   *logBuffer
	server *server
}

// testConfig: no random declines, no processing delay, every log level.
func testConfig() config {
	return config{
		host:           "127.0.0.1",
		logLevel:       slog.LevelDebug,
		declineRate:    0,
		maxAmountCents: 100_000,
		maxPayments:    100,
	}
}

// newTestShop starts the service; each change (if any) is applied to it first.
func newTestShop(t *testing.T, cfg config, random func() float64, changes ...func(*server)) *testShop {
	t.Helper()
	logs := &logBuffer{}
	srv := newServer(cfg, newLogger(logs, cfg.logLevel), random)
	for _, change := range changes {
		change(srv)
	}
	ts := httptest.NewServer(srv.handler())
	t.Cleanup(ts.Close)
	return &testShop{t: t, url: ts.URL, logs: logs, server: srv}
}

// always returns a "random" function that always returns value.
func always(value float64) func() float64 {
	return func() float64 { return value }
}

// call sends a request and returns the status and the parsed JSON body.
func (s *testShop) call(method, path, body string, headers ...string) (int, map[string]any) {
	s.t.Helper()
	request, err := http.NewRequestWithContext(s.t.Context(), method, s.url+path, strings.NewReader(body))
	if err != nil {
		s.t.Fatal(err)
	}
	for i := 0; i+1 < len(headers); i += 2 {
		request.Header.Set(headers[i], headers[i+1])
	}
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		s.t.Fatal(err)
	}
	defer func() { _ = response.Body.Close() }()
	raw, err := io.ReadAll(response.Body)
	if err != nil {
		s.t.Fatal(err)
	}
	var parsed map[string]any
	if len(raw) > 0 {
		if err := json.Unmarshal(raw, &parsed); err != nil {
			s.t.Fatalf("answer is not a JSON object: %q", raw)
		}
	}
	return response.StatusCode, parsed
}

const validAuthorization = `{"order_id":"order-1","amount_cents":6993,"currency":"EUR"}`

// authorize authorizes a payment of 69.93 EUR and returns its ID.
func (s *testShop) authorize() string {
	s.t.Helper()
	status, body := s.call("POST", "/payments/authorize", validAuthorization)
	if status != http.StatusCreated {
		s.t.Fatalf("authorize answered %d: %v", status, body)
	}
	id, _ := body["payment_id"].(string)
	return id
}
