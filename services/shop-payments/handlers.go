package main

// The payments HTTP API (ADR 0015 defines the contract with shop-orders; ADR 0016 the
// simulation). JSON in and out; errors answer {"error": "<code>", "message": "<text>"}.
//
//	GET  /healthz                          liveness, for Compose and Kubernetes
//	POST /payments/authorize               {"order_id", "amount_cents", "currency"}
//	POST /payments/{payment_id}/capture
//	GET  /payments/{payment_id}
//	GET  /metrics                          Prometheus metrics (ADR 0017)
//	     /admin/...                        fault hooks, with FAULT_TOKEN (ADR 0018)

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"regexp"
	"strings"
	"time"

	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
)

// statusClientGaveUp is logged when the caller hangs up before the answer is ready, as
// nginx does. It is never sent: nobody is left to receive it.
const statusClientGaveUp = 499

var currencyCode = regexp.MustCompile(`^[A-Z]{3}$`)

type server struct {
	cfg    config
	logger *slog.Logger
	store  *store
	// random returns a number in [0, 1): math/rand in production, fixed in tests.
	random  func() float64
	tracing *sdktrace.TracerProvider
	metrics *metrics
	faults  *faults
	// exit ends the process (os.Exit); the crash fault calls it, tests replace it.
	exit func(code int)
}

func newServer(cfg config, logger *slog.Logger, random func() float64) *server {
	return &server{
		cfg:     cfg,
		logger:  logger,
		store:   newStore(cfg.maxPayments),
		random:  random,
		tracing: newTracerProvider(),
		metrics: newMetrics(),
		faults:  newFaults(time.Now),
		exit:    os.Exit,
	}
}

// handler is the whole API: each request gets a span, a log line and a metric.
func (s *server) handler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /healthz", s.healthz) // the probe: faults do not reach it
	mux.Handle("POST /payments/authorize", s.withFaults(s.authorize))
	mux.Handle("POST /payments/{payment_id}/capture", s.withFaults(s.capture))
	mux.Handle("GET /payments/{payment_id}", s.withFaults(s.getPayment))
	mux.HandleFunc("/", notFoundRoute)

	// Scrapes and fault hooks are not the shop's traffic: not logged, traced or counted.
	root := http.NewServeMux()
	root.Handle("GET "+metricsPath, s.metrics.handler())
	if s.cfg.faultToken != "" { // without a token, /admin/... is an unknown route
		root.Handle("/admin/", s.adminRoutes())
	}
	root.Handle("/", traced(s.logRequests(recoverPanics(otelhttp.RouteMiddleware(mux))), s.tracing))
	return root
}

func (s *server) healthz(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
}

type authorizeRequest struct {
	OrderID     string `json:"order_id"`
	AmountCents int64  `json:"amount_cents"`
	Currency    string `json:"currency"`
}

func (s *server) authorize(w http.ResponseWriter, r *http.Request) {
	ctx := r.Context()
	log := loggerFrom(ctx)
	var body authorizeRequest
	if err := decodeJSON(w, r, &body); err != nil {
		problem(w, http.StatusBadRequest, "invalid_request", err.Error())
		return
	}
	if err := body.validate(); err != nil {
		problem(w, http.StatusBadRequest, "invalid_request", err.Error())
		return
	}
	if !s.process(ctx, w, "authorize") {
		return
	}
	if code := s.decline(body.AmountCents); code != "" {
		// The card, not the shop, said no: a warning, and 402 for shop-orders.
		log.WarnContext(ctx, "payment declined",
			"order_id", body.OrderID, "amount_cents", body.AmountCents, "code", code)
		problem(w, http.StatusPaymentRequired, code, "the payment was declined")
		return
	}
	p := payment{
		ID:          "pay_" + rand.Text(),
		OrderID:     body.OrderID,
		AmountCents: body.AmountCents,
		Currency:    body.Currency,
		Status:      "authorized",
	}
	if evicted := s.store.add(p); evicted != "" {
		log.DebugContext(ctx, "payment dropped to make room", "payment_id", evicted)
	}
	log.InfoContext(ctx, "payment authorized",
		"payment_id", p.ID, "order_id", p.OrderID, "amount_cents", p.AmountCents)
	writeJSON(w, http.StatusCreated, p)
}

func (b authorizeRequest) validate() error {
	switch {
	case b.OrderID == "" || len(b.OrderID) > 64:
		return errors.New("order_id must be 1 to 64 characters")
	case b.AmountCents < 1:
		return errors.New("amount_cents must be a whole number above 0")
	case !currencyCode.MatchString(b.Currency):
		return errors.New("currency must be three capital letters, such as EUR")
	}
	return nil
}

// decline returns why a payment of amountCents is declined, or "" to approve it.
func (s *server) decline(amountCents int64) string {
	switch {
	case amountCents > s.cfg.maxAmountCents:
		return "amount_limit"
	case s.random() < s.cfg.declineRate:
		return "card_declined"
	}
	return ""
}

func (s *server) capture(w http.ResponseWriter, r *http.Request) {
	ctx := r.Context()
	log := loggerFrom(ctx)
	if !s.process(ctx, w, "capture") {
		return
	}
	p, result := s.store.capture(r.PathValue("payment_id"))
	switch result {
	case notFound:
		paymentNotFound(w)
		return
	case alreadyCaptured:
		// Harmless: a caller that retries after a lost answer gets the same result.
		log.InfoContext(ctx, "payment already captured", "payment_id", p.ID)
	case captured:
		log.InfoContext(ctx, "payment captured",
			"payment_id", p.ID, "order_id", p.OrderID, "amount_cents", p.AmountCents)
	}
	writeJSON(w, http.StatusOK, p)
}

func (s *server) getPayment(w http.ResponseWriter, r *http.Request) {
	p, ok := s.store.get(r.PathValue("payment_id"))
	if !ok {
		paymentNotFound(w)
		return
	}
	writeJSON(w, http.StatusOK, p)
}

// process waits the simulated card network time. It returns false, having answered
// nothing, when the caller has hung up (shop-orders' deadline passed): during that time,
// or before, such as during a latency fault.
func (s *server) process(ctx context.Context, w http.ResponseWriter, step string) bool {
	if s.cfg.processingDelay > 0 {
		wait := time.Duration(float64(s.cfg.processingDelay) * (0.5 + s.random()))
		timer := time.NewTimer(wait)
		select {
		case <-timer.C:
		case <-ctx.Done():
		}
		timer.Stop()
	}
	if ctx.Err() != nil {
		loggerFrom(ctx).WarnContext(ctx, "caller gave up", "step", step)
		w.WriteHeader(statusClientGaveUp) // only for the request log line
		return false
	}
	return true
}

func notFoundRoute(w http.ResponseWriter, r *http.Request) {
	problem(w, http.StatusNotFound, "not_found", fmt.Sprintf("no route for %s %s", r.Method, r.URL.Path))
}

func paymentNotFound(w http.ResponseWriter) {
	problem(w, http.StatusNotFound, "payment_not_found", "no payment with that ID")
}

// decodeJSON reads one JSON object of at most 1 MB into v. Numbers must be numbers:
// "6993" (text) or 69.93 for amount_cents are refused, not converted.
// maxBodyBytes is the largest request body payments reads.
const maxBodyBytes = 1 << 20

func decodeJSON(w http.ResponseWriter, r *http.Request, v any) error {
	decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, maxBodyBytes))
	if err := decoder.Decode(v); err != nil {
		return fmt.Errorf("the body is not a valid JSON object: %s", strings.TrimPrefix(err.Error(), "json: "))
	}
	if decoder.More() {
		return errors.New("the body must be one JSON object")
	}
	return nil
}

func problem(w http.ResponseWriter, status int, code, message string) {
	writeJSON(w, status, map[string]string{"error": code, "message": message})
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v) // the caller may be gone; nothing else to do
}
