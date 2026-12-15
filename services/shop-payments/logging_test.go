package main

import (
	"context"
	"errors"
	"log/slog"
	"testing"
)

func TestLevelNamesMatchTheOtherServices(t *testing.T) {
	tests := []struct {
		level slog.Level
		want  string
	}{
		{slog.LevelDebug, "debug"},
		{slog.LevelInfo, "info"},
		{slog.LevelWarn, "warn"},
		{slog.LevelError, "error"},
		{levelFatal, "fatal"},
	}
	for _, tt := range tests {
		t.Run(tt.want, func(t *testing.T) {
			logs := &logBuffer{}
			newLogger(logs, slog.LevelDebug).Log(context.Background(), tt.level, "something happened")

			line := logs.lines(t)[0]
			if line["level"] != tt.want {
				t.Errorf("level = %v, want %s", line["level"], tt.want)
			}
		})
	}
}

func TestOneFlatJSONObjectPerLine(t *testing.T) {
	logs := &logBuffer{}
	newLogger(logs, slog.LevelInfo).Info("payment captured", "payment_id", "pay_1", "amount_cents", 6993)

	line := logs.lines(t)[0]
	want := map[string]any{
		"level":        "info",
		"service":      "shop-payments",
		"msg":          "payment captured",
		"payment_id":   "pay_1",
		"amount_cents": 6993.0,
	}
	if !matches(line, want) || len(line) != len(want)+1 { // + time
		t.Errorf("line = %v, want %v and a time", line, want)
	}
	if time, _ := line["time"].(string); !isoTime.MatchString(time) {
		t.Errorf("time = %q, want ISO 8601 UTC with milliseconds", time)
	}
}

func TestLinesBelowTheLevelAreDropped(t *testing.T) {
	logs := &logBuffer{}
	logger := newLogger(logs, slog.LevelWarn)
	logger.Info("not written")
	logger.Warn("written")

	lines := logs.lines(t)
	if len(lines) != 1 || lines[0]["msg"] != "written" {
		t.Errorf("lines = %v, want only the warning", lines)
	}
}

func TestAnErrorBecomesAnErrField(t *testing.T) {
	logs := &logBuffer{}
	newLogger(logs, slog.LevelInfo).Error("payments failed to start", "err", errValue(errors.New("port in use")))

	err, _ := logs.lines(t)[0]["err"].(map[string]any)
	if err["type"] != "*errors.errorString" || err["message"] != "port in use" {
		t.Errorf("err = %v", err)
	}
}
