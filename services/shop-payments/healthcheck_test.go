package main

import (
	"bytes"
	"net"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestTheHealthcheckPassesWhenTheServiceAnswers(t *testing.T) {
	shop := newTestShop(t, testConfig(), always(0.5))
	var stderr bytes.Buffer

	code := healthcheck(t.Context(), env("PORT", portOf(t, shop.url)), &stderr)

	if code != 0 {
		t.Errorf("exit code %d, want 0; stderr %q", code, stderr.String())
	}
}

func TestTheHealthcheckFails(t *testing.T) {
	failing := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusServiceUnavailable)
	}))
	t.Cleanup(failing.Close)
	closed := httptest.NewServer(http.NotFoundHandler())
	closedPort := portOf(t, closed.URL)
	closed.Close() // nothing listens there any more

	tests := []struct {
		name, port, want string
	}{
		{"when the service answers an error", portOf(t, failing.URL), "answered 503"},
		{"when nothing listens", closedPort, "refused"},
		{"when the settings are not valid", "eighty", "PORT must be"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			var stderr bytes.Buffer

			code := healthcheck(t.Context(), env("PORT", tt.port), &stderr)

			if code != 1 || !strings.Contains(stderr.String(), tt.want) {
				t.Errorf("exit code %d, stderr %q; want 1 and %q", code, stderr.String(), tt.want)
			}
		})
	}
}

// portOf returns the port of a test server's URL, such as "http://127.0.0.1:54321".
func portOf(t *testing.T, url string) string {
	t.Helper()
	_, port, err := net.SplitHostPort(strings.TrimPrefix(url, "http://"))
	if err != nil {
		t.Fatal(err)
	}
	return port
}
