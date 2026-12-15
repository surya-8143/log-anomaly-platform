package main

import (
	"context"
	"net/http"
	"strings"
	"sync"
	"testing"
	"time"
)

// testToken is a made-up FAULT_TOKEN for these tests.
const testToken = "test-token-0123456789abcdef"

var withToken = []string{"Authorization", "Bearer " + testToken}

// newFaultyShop is payments with the fault hooks on.
func newFaultyShop(t *testing.T, changes ...func(*server)) *testShop {
	t.Helper()
	cfg := testConfig()
	cfg.faultToken = testToken
	return newTestShop(t, cfg, always(0.5), changes...)
}

func TestFaultHooksAreOffWithoutAToken(t *testing.T) {
	shop := newTestShop(t, testConfig(), always(0.5))

	status, body := shop.call("GET", "/admin/faults", "", withToken...)

	if status != http.StatusNotFound || body["error"] != "not_found" {
		t.Errorf("answered %d %v, want 404: the routes do not exist", status, body)
	}
}

func TestAdminRequestsNeedTheToken(t *testing.T) {
	tests := []struct {
		name          string
		authorization string
		wantReason    string
	}{
		{"no header", "", "no_token"},
		{"another scheme", "Basic " + testToken, "no_token"},
		{"an empty token", "Bearer ", "no_token"},
		{"a wrong token", "Bearer wrong-token-0123456789", "wrong_token"},
		{"the token cut short", "Bearer " + testToken[:20], "wrong_token"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			shop := newFaultyShop(t)

			status, body := shop.call("PUT", "/admin/faults", `{"error_rate":1}`, "Authorization", tt.authorization)

			if status != http.StatusUnauthorized || body["error"] != "unauthorized" {
				t.Errorf("answered %d %v, want 401", status, body)
			}
			line := shop.logs.line(t, map[string]any{"msg": "admin request refused"})
			if line["level"] != "warn" || line["reason"] != tt.wantReason || line["path"] != "/admin/faults" {
				t.Errorf("line = %v, want a warning with reason %s", line, tt.wantReason)
			}
			if shop.server.faults.active().ErrorRate != 0 {
				t.Error("a refused request switched a fault on")
			}
		})
	}
}

func TestTheTokenIsNeverLogged(t *testing.T) {
	shop := newFaultyShop(t)

	shop.call("GET", "/admin/faults", "", withToken...)
	shop.call("GET", "/admin/faults", "", "Authorization", "Bearer "+testToken+"x")
	shop.logs.line(t, map[string]any{"msg": "admin request refused"})

	for _, line := range shop.logs.lines(t) {
		for key, value := range line {
			if text, ok := value.(string); ok && strings.Contains(text, testToken) {
				t.Errorf("the token is in the %q field of %v", key, line)
			}
		}
	}
}

func TestFaultSettingsAreChecked(t *testing.T) {
	tests := []struct{ name, body string }{
		{"an error rate above 1", `{"error_rate":1.5}`},
		{"a negative error rate", `{"error_rate":-0.1}`},
		{"a number as text", `{"error_rate":"0.3"}`},
		{"latency too long", `{"latency_ms":60001}`},
		{"latency with a fraction", `{"latency_ms":1.5}`},
		{"a leak too fast", `{"leak_mb_per_s":101}`},
		{"a zero duration", `{"latency_ms":10,"duration_s":0}`},
		{"a misspelt field", `{"latency":500}`},
		{"not JSON", `{latency_ms`},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			shop := newFaultyShop(t)

			status, body := shop.call("PUT", "/admin/faults", tt.body, withToken...)

			if status != http.StatusBadRequest || body["error"] != "invalid_request" {
				t.Errorf("answered %d %v, want 400 invalid_request", status, body)
			}
		})
	}
}

func TestAdminRequestsAreSilent(t *testing.T) {
	shop := newFaultyShop(t)

	shop.call("PUT", "/admin/faults", `{"latency_ms":1}`, withToken...)
	shop.call("GET", "/admin/faults", "", withToken...)
	shop.call("DELETE", "/admin/faults", "", withToken...)
	shop.call("GET", "/healthz", "") // a request that is logged, to wait for
	shop.logs.atLeast(t, 1)

	lines := shop.logs.lines(t)
	if len(lines) != 1 || lines[0]["route"] != "/healthz" {
		t.Errorf("lines = %v, want only the /healthz request: a fault must not announce itself", lines)
	}
	if text := shop.metricsText(); strings.Contains(text, "/admin") {
		t.Error("admin requests were counted in the metrics")
	}
}

func TestAnErrorFaultLooksLikeABug(t *testing.T) {
	shop := newFaultyShop(t)
	status, state := shop.call("PUT", "/admin/faults", `{"error_rate":1}`, withToken...)
	if status != http.StatusOK || state["error_rate"] != 1.0 {
		t.Fatalf("PUT answered %d %v", status, state)
	}

	status, body := shop.call("POST", "/payments/authorize", validAuthorization)

	if status != http.StatusInternalServerError || body["error"] != "internal" {
		t.Fatalf("answered %d %v, want the 500 a bug gives", status, body)
	}
	failed := shop.logs.line(t, map[string]any{"msg": "unexpected error"})
	if err, _ := failed["err"].(map[string]any); err["message"] != errInjected.Error() {
		t.Errorf("err = %v", failed["err"])
	}
	completed := shop.logs.line(t, map[string]any{"msg": "request completed", "status_code": 500.0})
	if completed["route"] != "/payments/authorize" || completed["level"] != "error" {
		t.Errorf("line = %v, want the route and level error", completed)
	}
	if len(shop.server.store.payments) != 0 {
		t.Error("a payment was kept")
	}
	if status, _ := shop.call("GET", "/healthz", ""); status != http.StatusOK {
		t.Errorf("/healthz answered %d: probes are not hit by faults", status)
	}
}

func TestAnErrorFaultHitsItsShareOfRequests(t *testing.T) {
	tests := []struct {
		errorRate, draw float64
		want            int
	}{
		{0.3, 0.29, http.StatusInternalServerError},
		{0.3, 0.31, http.StatusCreated},
		{0, 0, http.StatusCreated}, // off, even for the lowest draw
	}
	for _, tt := range tests {
		shop := newFaultyShop(t, func(s *server) { s.random = always(tt.draw) })
		shop.server.faults.apply(faultSettings{ErrorRate: tt.errorRate})

		if status, _ := shop.call("POST", "/payments/authorize", validAuthorization); status != tt.want {
			t.Errorf("rate %v, draw %v: answered %d, want %d", tt.errorRate, tt.draw, status, tt.want)
		}
	}
}

func TestALatencyFaultSlowsTheShopNotTheProbe(t *testing.T) {
	shop := newFaultyShop(t)
	shop.call("PUT", "/admin/faults", `{"latency_ms":200}`, withToken...)

	started := time.Now()
	shop.call("GET", "/payments/pay_unknown", "")
	slow := time.Since(started)
	started = time.Now()
	shop.call("GET", "/healthz", "")
	probe := time.Since(started)

	if slow < 180*time.Millisecond {
		t.Errorf("a payment request took %v, want at least the 200 ms latency", slow)
	}
	if probe > 150*time.Millisecond {
		t.Errorf("/healthz took %v: probes are not hit by faults", probe)
	}
}

func TestALatencyFaultKeepsTheRequestBody(t *testing.T) {
	// The fault reads the body before waiting (readBodyFirst); the handler must still get
	// all of it, and a body over the limit must still be refused.
	tests := []struct {
		name       string
		body       string
		wantStatus int
	}{
		{"a payment", validAuthorization, http.StatusCreated},
		{"a body over 1 MB", `{"order_id":"` + strings.Repeat("x", maxBodyBytes) + `"}`, http.StatusBadRequest},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			shop := newFaultyShop(t)
			shop.call("PUT", "/admin/faults", `{"latency_ms":20}`, withToken...)

			status, body := shop.call("POST", "/payments/authorize", tt.body)

			if status != tt.wantStatus {
				t.Fatalf("status = %d, want %d: %v", status, tt.wantStatus, body)
			}
			if status == http.StatusCreated && (body["order_id"] != "order-1" || body["amount_cents"] != 6993.0) {
				t.Errorf("answer = %v, want the request's order and amount", body)
			}
		})
	}
}

func TestFaultsSwitchOffWhenTheirTimeIsUp(t *testing.T) {
	clock := &fakeClock{at: time.Date(2026, 12, 15, 10, 0, 0, 0, time.UTC)}
	shop := newFaultyShop(t, func(s *server) { s.faults.now = clock.now })

	_, state := shop.call("PUT", "/admin/faults", `{"error_rate":1,"leak_mb_per_s":1,"duration_s":60}`, withToken...)
	if state["expires_at"] != "2026-12-15T10:01:00.000Z" {
		t.Fatalf("expires_at = %v", state["expires_at"])
	}
	shop.server.faults.grow()

	clock.advance(60 * time.Second)

	_, state = shop.call("GET", "/admin/faults", "", withToken...)
	want := map[string]any{"error_rate": 0.0, "latency_ms": 0.0, "leak_mb_per_s": 0.0, "leaked_mb": 0.0, "expires_at": nil}
	if !matches(state, want) {
		t.Errorf("state = %v, want all off", state)
	}
}

func TestALeakGrowsUpToTheCapAndIsFreed(t *testing.T) {
	shop := newFaultyShop(t, func(s *server) { s.faults.leakCapMB = 5 })
	shop.call("PUT", "/admin/faults", `{"leak_mb_per_s":2}`, withToken...)

	var leaked []float64
	for range 4 {
		shop.server.faults.grow() // what leakLoop does every second
		_, state := shop.call("GET", "/admin/faults", "", withToken...)
		mb, _ := state["leaked_mb"].(float64)
		leaked = append(leaked, mb)
	}
	_, cleared := shop.call("DELETE", "/admin/faults", "", withToken...)

	if want := []float64{2, 4, 5, 5}; !equalFloats(leaked, want) {
		t.Errorf("leaked = %v MB, want %v", leaked, want)
	}
	if cleared["leaked_mb"] != 0.0 || cleared["leak_mb_per_s"] != 0.0 {
		t.Errorf("after DELETE: %v, want the leak gone", cleared)
	}
}

func TestTheLeakLoopGrowsTheLeakUntilStopped(t *testing.T) {
	shop := newFaultyShop(t, func(s *server) { s.faults.leakCapMB = 3 })
	shop.call("PUT", "/admin/faults", `{"leak_mb_per_s":1}`, withToken...)
	ctx, stop := context.WithCancel(t.Context())
	stopped := make(chan struct{})
	// Every millisecond instead of every second; the leak is still 1 MB a step.
	go func() { shop.server.faults.leakLoop(ctx, time.Millisecond); close(stopped) }()

	eventually(t, "the leak to reach its 3 MB cap", func() bool {
		_, state := shop.call("GET", "/admin/faults", "", withToken...)
		return state["leaked_mb"] == 3.0
	})
	stop()

	select {
	case <-stopped:
	case <-time.After(time.Second):
		t.Fatal("leakLoop did not return after its context ended")
	}
}

func TestACrashAnswersThenEndsTheProcess(t *testing.T) {
	exited := make(chan int, 1)
	shop := newFaultyShop(t, func(s *server) { s.exit = func(code int) { exited <- code } })

	status, body := shop.call("POST", "/admin/crash", "", withToken...)

	if status != http.StatusAccepted || body["status"] != "crashing" {
		t.Errorf("answered %d %v, want 202", status, body)
	}
	select {
	case code := <-exited:
		if code != 1 {
			t.Errorf("exit code = %d, want 1", code)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("the process was not ended")
	}
	if lines := shop.logs.lines(t); len(lines) != 0 {
		t.Errorf("lines = %v: a crash says nothing", lines)
	}
}

type fakeClock struct {
	mu sync.Mutex
	at time.Time
}

func (c *fakeClock) now() time.Time {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.at
}

func (c *fakeClock) advance(d time.Duration) {
	c.mu.Lock()
	defer c.mu.Unlock()
	c.at = c.at.Add(d)
}

func equalFloats(a, b []float64) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}
