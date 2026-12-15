package main

import (
	"context"
	"fmt"
	"io"
	"net"
	"net/http"
	"strconv"
	"time"
)

// healthcheckTimeout is how long `shop-payments healthcheck` waits for an answer.
const healthcheckTimeout = 2 * time.Second

// healthcheck is `shop-payments healthcheck`, the container's health check (ADR 0020):
// the image holds only this program, with no curl or wget, so the program asks its own
// /healthz on this machine. It returns the exit code, 0 when healthy, and writes the
// reason to stderr when not (Docker keeps it with the health status).
func healthcheck(ctx context.Context, getenv func(string) string, stderr io.Writer) int {
	cfg, err := loadConfig(getenv)
	if err != nil {
		_, _ = fmt.Fprintln(stderr, "unhealthy:", err)
		return 1
	}
	url := "http://" + net.JoinHostPort("127.0.0.1", strconv.Itoa(cfg.port)) + "/healthz"
	if err := probe(ctx, url); err != nil {
		_, _ = fmt.Fprintln(stderr, "unhealthy:", err)
		return 1
	}
	return 0
}

// probe returns nil when url answers 200 within healthcheckTimeout.
func probe(ctx context.Context, url string) error {
	ctx, cancel := context.WithTimeout(ctx, healthcheckTimeout)
	defer cancel()
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return err
	}
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		return err
	}
	defer func() { _ = response.Body.Close() }()
	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("%s answered %d", url, response.StatusCode)
	}
	return nil
}
