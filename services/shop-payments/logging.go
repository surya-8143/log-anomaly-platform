package main

// The shared JSON log line (ADR 0014), written with Go's log/slog:
//
//	{"time":"2026-12-15T09:00:00.000Z","level":"info","msg":"payment authorized",
//	 "service":"shop-payments","request_id":"…","trace_id":"4bf9…","span_id":"00f0…",
//	 "payment_id":"pay_…","amount_cents":6993}
//
// slog always writes time, level and msg first; JSON parsers do not care about key order.
// The message is fixed text, and values go in their own fields. Lines written while
// handling a request carry request_id, trace_id and span_id (ADR 0017); see logRequests.

import (
	"context"
	"fmt"
	"io"
	"log/slog"
)

const service = "shop-payments"

// levelFatal is for errors that stop the service; slog has no level of its own for them.
const levelFatal = slog.Level(12)

// levelNames are the level names every shop service writes (ADR 0014).
var levelNames = map[slog.Level]string{
	slog.LevelDebug: "debug",
	slog.LevelInfo:  "info",
	slog.LevelWarn:  "warn",
	slog.LevelError: "error",
	levelFatal:      "fatal",
}

// newLogger writes JSON lines to w, dropping those below level.
func newLogger(w io.Writer, level slog.Level) *slog.Logger {
	handler := slog.NewJSONHandler(w, &slog.HandlerOptions{Level: level, ReplaceAttr: shopFormat})
	return slog.New(handler).With("service", service)
}

// shopFormat changes slog's own fields to the shared format: the time in UTC with
// milliseconds, and the level as a lowercase name ("warn", not "WARN").
func shopFormat(groups []string, attr slog.Attr) slog.Attr {
	if len(groups) > 0 {
		return attr
	}
	switch attr.Key {
	case slog.TimeKey:
		return slog.String(slog.TimeKey, attr.Value.Time().UTC().Format("2006-01-02T15:04:05.000Z"))
	case slog.LevelKey:
		if level, ok := attr.Value.Any().(slog.Level); ok {
			return slog.String(slog.LevelKey, levelName(level))
		}
	}
	return attr
}

func levelName(level slog.Level) string {
	switch {
	case level >= levelFatal:
		return "fatal"
	case level >= slog.LevelError:
		return "error"
	case level >= slog.LevelWarn:
		return "warn"
	case level >= slog.LevelInfo:
		return "info"
	default:
		return "debug"
	}
}

// errValue is an error as the shared format writes it: {"type", "message"}.
func errValue(err error) slog.Value {
	return slog.GroupValue(
		slog.String("type", fmt.Sprintf("%T", err)),
		slog.String("message", err.Error()),
	)
}

type loggerKey struct{}

// withLogger returns a context carrying logger, for the handlers of one request.
func withLogger(ctx context.Context, logger *slog.Logger) context.Context {
	return context.WithValue(ctx, loggerKey{}, logger)
}

// loggerFrom returns the request's logger, which adds request_id to every line.
func loggerFrom(ctx context.Context) *slog.Logger {
	if logger, ok := ctx.Value(loggerKey{}).(*slog.Logger); ok {
		return logger
	}
	return slog.Default()
}
