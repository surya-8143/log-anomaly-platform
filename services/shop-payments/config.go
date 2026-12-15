package main

import (
	"fmt"
	"log/slog"
	"strconv"
	"time"
)

// config holds the service's settings, read from environment variables with defaults
// for the laptop.
type config struct {
	host string
	port int
	// logLevel drops lines below it (ADR 0014 names: debug, info, warn, error, fatal).
	logLevel slog.Level
	// declineRate is the share of payments declined at random (0 to 1), as real card
	// traffic always has some (ADR 0016).
	declineRate float64
	// maxAmountCents is the largest amount approved; larger ones are always declined.
	maxAmountCents int64
	// processingDelay is the simulated card network time; each call waits a random
	// 0.5x to 1.5x of it.
	processingDelay time.Duration
	// maxPayments kept in memory; past this, the oldest is dropped.
	maxPayments int
	// faultToken turns the fault hooks on (ADR 0018) for callers that send it; empty, the
	// default, leaves them off. Never logged.
	faultToken string
}

// loadConfig reads the settings; the error names the variable that is not valid.
func loadConfig(getenv func(string) string) (config, error) {
	cfg := config{host: getenv("HOST")}
	if cfg.host == "" {
		cfg.host = "0.0.0.0"
	}
	var err error
	if cfg.port, err = integer(getenv, "PORT", 8102, 0, 65_535); err != nil {
		return config{}, err
	}
	if cfg.logLevel, err = logLevel(getenv, "LOG_LEVEL", slog.LevelInfo); err != nil {
		return config{}, err
	}
	if cfg.declineRate, err = fraction(getenv, "DECLINE_RATE", 0.03); err != nil {
		return config{}, err
	}
	maxAmount, err := integer(getenv, "MAX_AMOUNT_CENTS", 100_000, 1, 100_000_000)
	if err != nil {
		return config{}, err
	}
	cfg.maxAmountCents = int64(maxAmount)
	delayMs, err := integer(getenv, "PROCESSING_DELAY_MS", 40, 0, 10_000)
	if err != nil {
		return config{}, err
	}
	cfg.processingDelay = time.Duration(delayMs) * time.Millisecond
	if cfg.maxPayments, err = integer(getenv, "MAX_PAYMENTS", 100_000, 1, 10_000_000); err != nil {
		return config{}, err
	}
	if cfg.faultToken, err = secret(getenv, "FAULT_TOKEN"); err != nil {
		return config{}, err
	}
	return cfg, nil
}

// secret reads a token: empty, or 16 to 256 characters. The error gives only its length,
// never the value.
func secret(getenv func(string) string, name string) (string, error) {
	raw := getenv(name)
	if raw != "" && (len(raw) < 16 || len(raw) > 256) {
		return "", fmt.Errorf("%s must be 16 to 256 characters, or empty to leave the fault hooks off; got %d characters", name, len(raw))
	}
	return raw, nil
}

func integer(getenv func(string) string, name string, fallback, low, high int) (int, error) {
	raw := getenv(name)
	if raw == "" {
		return fallback, nil
	}
	value, err := strconv.Atoi(raw)
	if err != nil || value < low || value > high {
		return 0, fmt.Errorf("%s must be a whole number from %d to %d, got %q", name, low, high, raw)
	}
	return value, nil
}

func fraction(getenv func(string) string, name string, fallback float64) (float64, error) {
	raw := getenv(name)
	if raw == "" {
		return fallback, nil
	}
	value, err := strconv.ParseFloat(raw, 64)
	if err != nil || value < 0 || value > 1 {
		return 0, fmt.Errorf("%s must be a number from 0 to 1, got %q", name, raw)
	}
	return value, nil
}

func logLevel(getenv func(string) string, name string, fallback slog.Level) (slog.Level, error) {
	raw := getenv(name)
	if raw == "" {
		return fallback, nil
	}
	for level, levelName := range levelNames {
		if levelName == raw {
			return level, nil
		}
	}
	return 0, fmt.Errorf("%s must be one of debug, info, warn, error, fatal, got %q", name, raw)
}
