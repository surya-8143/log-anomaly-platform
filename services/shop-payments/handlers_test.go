package main

import (
	"context"
	"errors"
	"net/http"
	"regexp"
	"strings"
	"testing"
	"time"
)

func TestAuthorizeApprovesAndKeepsThePayment(t *testing.T) {
	shop := newTestShop(t, testConfig(), always(0.5))

	status, body := shop.call("POST", "/payments/authorize", validAuthorization, "X-Request-Id", "req-9")

	if status != http.StatusCreated {
		t.Fatalf("status = %d, want 201: %v", status, body)
	}
	id, _ := body["payment_id"].(string)
	if !strings.HasPrefix(id, "pay_") {
		t.Errorf("payment_id = %q, want pay_…", id)
	}
	want := map[string]any{"order_id": "order-1", "amount_cents": 6993.0, "currency": "EUR", "status": "authorized"}
	if !matches(body, want) {
		t.Errorf("answer = %v, want %v", body, want)
	}
	if status, stored := shop.call("GET", "/payments/"+id, ""); status != http.StatusOK || stored["status"] != "authorized" {
		t.Errorf("GET answered %d %v", status, stored)
	}
	shop.logs.line(t, map[string]any{"msg": "payment authorized", "payment_id": id, "request_id": "req-9"})
}

func TestAuthorizeRefusesBodiesThatAreNotValid(t *testing.T) {
	tests := []struct {
		name string
		body string
	}{
		{"not JSON", `{not json`},
		{"an amount as text", `{"order_id":"o-1","amount_cents":"6993","currency":"EUR"}`},
		{"an amount with a fraction", `{"order_id":"o-1","amount_cents":69.93,"currency":"EUR"}`},
		{"a zero amount", `{"order_id":"o-1","amount_cents":0,"currency":"EUR"}`},
		{"a negative amount", `{"order_id":"o-1","amount_cents":-5,"currency":"EUR"}`},
		{"no order ID", `{"amount_cents":6993,"currency":"EUR"}`},
		{"an order ID too long", `{"order_id":"` + strings.Repeat("x", 65) + `","amount_cents":1,"currency":"EUR"}`},
		{"a lowercase currency", `{"order_id":"o-1","amount_cents":6993,"currency":"eur"}`},
		{"two objects", validAuthorization + validAuthorization},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			shop := newTestShop(t, testConfig(), always(0.5))

			status, body := shop.call("POST", "/payments/authorize", tt.body)

			if status != http.StatusBadRequest || body["error"] != "invalid_request" {
				t.Errorf("answered %d %v, want 400 invalid_request", status, body)
			}
			if len(shop.server.store.payments) != 0 {
				t.Error("a payment was kept")
			}
		})
	}
}

func TestDeclines(t *testing.T) {
	tests := []struct {
		name        string
		amountCents string
		declineRate float64
		random      float64
		wantStatus  int
		wantCode    string
	}{
		{"over the amount limit", "100001", 0, 0.99, http.StatusPaymentRequired, "amount_limit"},
		{"at the amount limit", "100000", 0, 0.99, http.StatusCreated, ""},
		{"drawn below the decline rate", "6993", 0.03, 0.01, http.StatusPaymentRequired, "card_declined"},
		{"drawn above the decline rate", "6993", 0.03, 0.5, http.StatusCreated, ""},
		{"a decline rate of 0", "6993", 0, 0, http.StatusCreated, ""},
		{"a decline rate of 1", "6993", 1, 0.999, http.StatusPaymentRequired, "card_declined"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			cfg := testConfig()
			cfg.declineRate = tt.declineRate
			shop := newTestShop(t, cfg, always(tt.random))
			body := `{"order_id":"o-1","amount_cents":` + tt.amountCents + `,"currency":"EUR"}`

			status, answer := shop.call("POST", "/payments/authorize", body)

			if status != tt.wantStatus {
				t.Fatalf("status = %d, want %d: %v", status, tt.wantStatus, answer)
			}
			if tt.wantCode == "" {
				return
			}
			if answer["error"] != tt.wantCode {
				t.Errorf("error = %v, want %s", answer["error"], tt.wantCode)
			}
			if len(shop.server.store.payments) != 0 {
				t.Error("a declined payment was kept")
			}
			line := shop.logs.line(t, map[string]any{"msg": "payment declined"})
			if line["level"] != "warn" || line["code"] != tt.wantCode {
				t.Errorf("log line = %v, want level warn and code %s", line, tt.wantCode)
			}
		})
	}
}

func TestCapture(t *testing.T) {
	shop := newTestShop(t, testConfig(), always(0.5))
	id := shop.authorize()

	status, body := shop.call("POST", "/payments/"+id+"/capture", "")
	if status != http.StatusOK || body["status"] != "captured" || body["payment_id"] != id {
		t.Fatalf("capture answered %d %v", status, body)
	}
	shop.logs.line(t, map[string]any{"msg": "payment captured", "payment_id": id})

	// A caller that retries gets the same answer.
	status, body = shop.call("POST", "/payments/"+id+"/capture", "")
	if status != http.StatusOK || body["status"] != "captured" {
		t.Errorf("second capture answered %d %v", status, body)
	}
	shop.logs.line(t, map[string]any{"msg": "payment already captured", "payment_id": id})

	status, body = shop.call("POST", "/payments/pay_unknown/capture", "")
	if status != http.StatusNotFound || body["error"] != "payment_not_found" {
		t.Errorf("unknown capture answered %d %v", status, body)
	}
}

func TestRoutes(t *testing.T) {
	tests := []struct {
		method, path string
		wantStatus   int
		wantError    string
	}{
		{"GET", "/healthz", http.StatusOK, ""},
		{"GET", "/payments/pay_unknown", http.StatusNotFound, "payment_not_found"},
		{"GET", "/basket", http.StatusNotFound, "not_found"},
		{"GET", "/payments/authorize/x", http.StatusNotFound, "not_found"},
	}
	for _, tt := range tests {
		t.Run(tt.method+" "+tt.path, func(t *testing.T) {
			shop := newTestShop(t, testConfig(), always(0.5))

			status, body := shop.call(tt.method, tt.path, "")

			if status != tt.wantStatus || (tt.wantError != "" && body["error"] != tt.wantError) {
				t.Errorf("answered %d %v, want %d %s", status, body, tt.wantStatus, tt.wantError)
			}
		})
	}
}

var isoTime = regexp.MustCompile(`^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$`)
var uuid = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$`)

func TestOneLogLinePerRequest(t *testing.T) {
	shop := newTestShop(t, testConfig(), always(0.5))
	id := shop.authorize()

	shop.call("POST", "/payments/"+id+"/capture", "", "X-Request-Id", "req-1")

	line := shop.logs.line(t, map[string]any{"msg": "request completed", "request_id": "req-1"})
	want := map[string]any{
		"level":       "info",
		"service":     "shop-payments",
		"method":      "POST",
		"route":       "/payments/{payment_id}/capture", // the pattern: IDs do not multiply routes
		"status_code": 200.0,
	}
	if !matches(line, want) {
		t.Errorf("line = %v, want %v", line, want)
	}
	if time, _ := line["time"].(string); !isoTime.MatchString(time) {
		t.Errorf("time = %q, want ISO 8601 UTC with milliseconds", time)
	}
	if _, ok := line["duration_ms"].(float64); !ok {
		t.Errorf("duration_ms = %v, want a number", line["duration_ms"])
	}
}

func TestLogLinesWithoutARouteOrARequestID(t *testing.T) {
	shop := newTestShop(t, testConfig(), always(0.5))

	shop.call("GET", "/basket", "")

	line := shop.logs.line(t, map[string]any{"msg": "request completed"})
	if route, ok := line["route"]; !ok || route != nil {
		t.Errorf("route = %v, want null", route)
	}
	if line["status_code"] != 404.0 || line["level"] != "info" {
		t.Errorf("line = %v, want status 404 at info (the caller's mistake)", line)
	}
	if id, _ := line["request_id"].(string); !uuid.MatchString(id) {
		t.Errorf("request_id = %q, want a new UUID", id)
	}
}

func TestACallerThatGivesUpIsLoggedAndNothingIsDone(t *testing.T) {
	// The caller (shop-orders) waits 100 ms; in each case payments is busy for longer.
	tests := []struct {
		name    string
		delay   time.Duration // the simulated processing time
		latency bool          // a 2 s latency fault, before the handler runs
		step    string
	}{
		{"during authorize's processing", 2 * time.Second, false, "authorize"},
		{"during capture's processing", 2 * time.Second, false, "capture"},
		{"during a latency fault, with no processing time", 0, true, "authorize"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			cfg := testConfig()
			cfg.processingDelay = tt.delay
			cfg.faultToken = testToken
			shop := newTestShop(t, cfg, always(0.5))
			if tt.latency {
				shop.call("PUT", "/admin/faults", `{"latency_ms":2000}`, withToken...)
			}
			path, body := "/payments/authorize", validAuthorization
			if tt.step == "capture" { // no body, as shop-orders sends it
				shop.server.store.add(payment{ID: "pay_kept", OrderID: "order-1", AmountCents: 6993, Currency: "EUR", Status: "authorized"})
				path, body = "/payments/pay_kept/capture", ""
			}
			ctx, cancel := context.WithTimeout(t.Context(), 100*time.Millisecond)
			defer cancel()
			request, err := http.NewRequestWithContext(ctx, "POST", shop.url+path, strings.NewReader(body))
			if err != nil {
				t.Fatal(err)
			}

			response, err := http.DefaultClient.Do(request)

			if err == nil {
				_ = response.Body.Close()
				t.Fatal("the request finished; want the caller to give up")
			}
			if !errors.Is(err, context.DeadlineExceeded) {
				t.Fatalf("err = %v, want the caller's deadline", err)
			}
			gaveUp := shop.logs.line(t, map[string]any{"msg": "caller gave up"})
			if gaveUp["level"] != "warn" || gaveUp["step"] != tt.step {
				t.Errorf("line = %v", gaveUp)
			}
			shop.logs.line(t, map[string]any{"msg": "request completed", "status_code": 499.0})
			// Nothing was done for a caller that is gone.
			if tt.step == "capture" {
				if kept, _ := shop.server.store.get("pay_kept"); kept.Status != "authorized" {
					t.Errorf("status = %q, want the payment still authorized", kept.Status)
				}
			} else if len(shop.server.store.payments) != 0 {
				t.Error("a payment was kept for a caller that gave up")
			}
		})
	}
}

func TestProcessingTakesTheSimulatedTime(t *testing.T) {
	cfg := testConfig()
	cfg.processingDelay = 40 * time.Millisecond
	// The wait is the delay times 0.5 to 1.5; a draw of 0.5 makes it exactly 40 ms.
	shop := newTestShop(t, cfg, always(0.5))
	started := time.Now()

	id := shop.authorize()
	status, body := shop.call("POST", "/payments/"+id+"/capture", "")

	if status != http.StatusOK || body["status"] != "captured" {
		t.Fatalf("capture answered %d %v", status, body)
	}
	if took := time.Since(started); took < 80*time.Millisecond {
		t.Errorf("authorize and capture took %v, want at least 2 × 40 ms", took)
	}
}

func TestAFullStoreDropsTheOldestPayment(t *testing.T) {
	cfg := testConfig()
	cfg.maxPayments = 2
	shop := newTestShop(t, cfg, always(0.5))
	oldest := shop.authorize()
	middle := shop.authorize()

	newest := shop.authorize()

	if status, _ := shop.call("GET", "/payments/"+oldest, ""); status != http.StatusNotFound {
		t.Errorf("the oldest payment answered %d, want 404: it was dropped", status)
	}
	for _, id := range []string{middle, newest} {
		if status, _ := shop.call("GET", "/payments/"+id, ""); status != http.StatusOK {
			t.Errorf("payment %s answered %d, want 200", id, status)
		}
	}
	dropped := shop.logs.line(t, map[string]any{"msg": "payment dropped to make room"})
	if dropped["payment_id"] != oldest || dropped["level"] != "debug" {
		t.Errorf("line = %v, want the oldest payment, at debug", dropped)
	}
}

func TestABugAnswers500(t *testing.T) {
	broken := func() float64 { panic("random source broken") }
	shop := newTestShop(t, testConfig(), broken)

	status, body := shop.call("POST", "/payments/authorize", validAuthorization)

	if status != http.StatusInternalServerError || body["error"] != "internal" {
		t.Fatalf("answered %d %v, want 500 internal", status, body)
	}
	line := shop.logs.line(t, map[string]any{"msg": "unexpected error"})
	err, _ := line["err"].(map[string]any)
	if err["type"] != "panic" || err["message"] != "random source broken" {
		t.Errorf("err = %v", err)
	}
	if stack, _ := err["stack"].(string); !strings.Contains(stack, "handlers.go") {
		t.Errorf("stack does not show where it happened: %q", stack)
	}
	completed := shop.logs.line(t, map[string]any{"msg": "request completed", "status_code": 500.0})
	if completed["level"] != "error" {
		t.Errorf("level = %v, want error (the shop failed)", completed["level"])
	}
}
