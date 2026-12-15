// Command shop-payments is the demo shop's payment service: simulated authorize and
// capture, with fake data only (no card details ever reach it). See ADR 0015 for the
// contract with shop-orders and ADR 0016 for the simulation.
//
// Settings come from environment variables: HOST, PORT, LOG_LEVEL, DECLINE_RATE,
// MAX_AMOUNT_CENTS, PROCESSING_DELAY_MS, MAX_PAYMENTS and FAULT_TOKEN (see config.go).
//
// `shop-payments healthcheck` asks the running service's /healthz and exits 0 when it
// answers: the container's health check (ADR 0020).
package main

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"math/rand/v2"
	"net"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"syscall"
	"time"
)

func main() {
	if len(os.Args) > 1 && os.Args[1] == "healthcheck" {
		os.Exit(healthcheck(context.Background(), os.Getenv, os.Stderr))
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	code := run(ctx, os.Getenv, os.Stdout)
	stop()
	os.Exit(code)
}

// run serves until ctx is cancelled (Ctrl+C, or SIGTERM from Compose and Kubernetes),
// then finishes open requests. It returns the process exit code.
func run(ctx context.Context, getenv func(string) string, stdout io.Writer) int {
	cfg, err := loadConfig(getenv)
	if err != nil {
		newLogger(stdout, slog.LevelInfo).Log(ctx, levelFatal, "invalid settings", "detail", err.Error())
		return 2
	}
	logger := newLogger(stdout, cfg.logLevel)
	logger.Info("payments starting",
		"port", cfg.port,
		"decline_rate", cfg.declineRate,
		"max_amount_cents", cfg.maxAmountCents,
		"processing_delay_ms", cfg.processingDelay.Milliseconds(),
		"fault_hooks", cfg.faultToken != "", // the token itself is never logged
	)

	// Simulated declines need no secure randomness; payment IDs use crypto/rand.
	srv := newServer(cfg, logger, rand.Float64) //nolint:gosec // G404: a simulation, not security
	httpServer := &http.Server{
		Handler:           srv.handler(),
		ReadHeaderTimeout: 5 * time.Second, // slow clients cannot hold connections open
		ReadTimeout:       10 * time.Second,
		WriteTimeout:      10 * time.Second,
		IdleTimeout:       60 * time.Second,
		ErrorLog:          slog.NewLogLogger(logger.Handler(), slog.LevelWarn),
	}
	var listenConfig net.ListenConfig
	listener, err := listenConfig.Listen(ctx, "tcp", net.JoinHostPort(cfg.host, strconv.Itoa(cfg.port)))
	if err != nil {
		logger.Log(ctx, levelFatal, "payments failed to start", "err", errValue(err))
		return 1
	}
	logger.Info("payments started", "address", "http://"+listener.Addr().String())
	if cfg.faultToken != "" {
		go srv.faults.leakLoop(ctx, time.Second) // grows a memory leak fault, if one is switched on
	}

	served := make(chan error, 1)
	go func() { served <- httpServer.Serve(listener) }()
	select {
	case err := <-served:
		logger.Log(ctx, levelFatal, "payments stopped unexpectedly", "err", errValue(err))
		return 1
	case <-ctx.Done():
	}

	logger.Info("payments stopping")
	shutdownCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	if err := httpServer.Shutdown(shutdownCtx); err != nil && !errors.Is(err, http.ErrServerClosed) {
		logger.Error("payments did not stop cleanly", "err", errValue(err))
		return 1
	}
	// Nothing to flush yet; with an exporter (a trace backend, later), the last spans
	// would be sent here.
	if err := srv.tracing.Shutdown(shutdownCtx); err != nil {
		logger.Error("payments did not stop cleanly", "err", errValue(err))
		return 1
	}
	return 0
}
