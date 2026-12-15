package main

import (
	"log/slog"
	"strings"
	"testing"
	"time"
)

// env makes a getenv function from name/value pairs.
func env(pairs ...string) func(string) string {
	values := map[string]string{}
	for i := 0; i+1 < len(pairs); i += 2 {
		values[pairs[i]] = pairs[i+1]
	}
	return func(name string) string { return values[name] }
}

func TestDefaultsForTheLaptop(t *testing.T) {
	cfg, err := loadConfig(env())
	if err != nil {
		t.Fatal(err)
	}
	want := config{
		host:            "0.0.0.0",
		port:            8102,
		logLevel:        slog.LevelInfo,
		declineRate:     0.03,
		maxAmountCents:  100_000,
		processingDelay: 40 * time.Millisecond,
		maxPayments:     100_000,
	}
	if cfg != want {
		t.Errorf("config = %+v, want %+v", cfg, want)
	}
}

func TestReadsEverySetting(t *testing.T) {
	cfg, err := loadConfig(env(
		"HOST", "127.0.0.1", "PORT", "9000", "LOG_LEVEL", "warn", "DECLINE_RATE", "0.5",
		"MAX_AMOUNT_CENTS", "500", "PROCESSING_DELAY_MS", "0", "MAX_PAYMENTS", "10",
		"FAULT_TOKEN", "a-made-up-token-16",
	))
	if err != nil {
		t.Fatal(err)
	}
	want := config{ //nolint:gosec // G101: the token is made up for the test
		host:           "127.0.0.1",
		port:           9000,
		logLevel:       slog.LevelWarn,
		declineRate:    0.5,
		maxAmountCents: 500,
		maxPayments:    10,
		faultToken:     "a-made-up-token-16",
	}
	if cfg != want {
		t.Errorf("config = %+v, want %+v", cfg, want)
	}
}

func TestNamesTheSettingThatIsNotValid(t *testing.T) {
	tests := []struct {
		name, value, want string
	}{
		{"PORT", "eighty", `PORT must be a whole number from 0 to 65535, got "eighty"`},
		{"PORT", "70000", "PORT must be a whole number"},
		{"DECLINE_RATE", "3%", `DECLINE_RATE must be a number from 0 to 1, got "3%"`},
		{"DECLINE_RATE", "1.5", "DECLINE_RATE must be a number from 0 to 1"},
		{"MAX_AMOUNT_CENTS", "0", "MAX_AMOUNT_CENTS must be a whole number"},
		{"PROCESSING_DELAY_MS", "-1", "PROCESSING_DELAY_MS must be a whole number"},
		{"MAX_PAYMENTS", "1e3", "MAX_PAYMENTS must be a whole number"},
		{"LOG_LEVEL", "verbose", "LOG_LEVEL must be one of debug, info, warn, error, fatal"},
	}
	for _, tt := range tests {
		t.Run(tt.name+"="+tt.value, func(t *testing.T) {
			_, err := loadConfig(env(tt.name, tt.value))
			if err == nil || !strings.Contains(err.Error(), tt.want) {
				t.Errorf("err = %v, want it to contain %q", err, tt.want)
			}
		})
	}
}

func TestAFaultTokenThatIsTooShortIsRefusedWithoutShowingIt(t *testing.T) {
	for _, token := range []string{"short-secret", strings.Repeat("x", 257)} {
		_, err := loadConfig(env("FAULT_TOKEN", token))

		if err == nil || !strings.Contains(err.Error(), "FAULT_TOKEN must be 16 to 256 characters") {
			t.Errorf("err = %v, want the length rule", err)
		} else if strings.Contains(err.Error(), token) {
			t.Errorf("err = %v: it shows the token", err)
		}
	}
}
