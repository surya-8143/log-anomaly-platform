package main

import (
	"context"
	"net/http"
	"strings"
	"testing"
	"time"
)

func TestRunRefusesSettingsThatAreNotValid(t *testing.T) {
	logs := &logBuffer{}

	code := run(t.Context(), env("PORT", "eighty"), logs)

	if code != 2 {
		t.Errorf("exit code = %d, want 2", code)
	}
	line := logs.lines(t)[0]
	if line["level"] != "fatal" || line["msg"] != "invalid settings" {
		t.Errorf("line = %v", line)
	}
	if detail, _ := line["detail"].(string); !strings.HasPrefix(detail, "PORT ") {
		t.Errorf("detail = %q, want it to name PORT", detail)
	}
}

func TestRunServesUntilStopped(t *testing.T) {
	logs := &logBuffer{}
	ctx, stop := context.WithCancel(t.Context())
	exited := make(chan int, 1)
	go func() { exited <- run(ctx, env("HOST", "127.0.0.1", "PORT", "0"), logs) }()

	started := logs.line(t, map[string]any{"msg": "payments started"})
	address, _ := started["address"].(string)
	for _, key := range []string{"request_id", "trace_id", "span_id"} {
		if _, ok := started[key]; ok {
			t.Errorf("%s on a line outside any request: %v", key, started)
		}
	}
	request, err := http.NewRequestWithContext(t.Context(), "GET", address+"/healthz", nil)
	if err != nil {
		t.Fatal(err)
	}
	response, err := http.DefaultClient.Do(request)
	if err != nil {
		t.Fatal(err)
	}
	_ = response.Body.Close()
	if response.StatusCode != http.StatusOK {
		t.Errorf("healthz answered %d", response.StatusCode)
	}

	stop() // as Ctrl+C or SIGTERM would
	select {
	case code := <-exited:
		if code != 0 {
			t.Errorf("exit code = %d, want 0", code)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("run did not return after being stopped")
	}
	logs.line(t, map[string]any{"msg": "payments stopping"})
}
