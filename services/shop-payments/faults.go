package main

// Fault hooks (ADR 0018): an admin API that makes this service misbehave on purpose, so
// the chaos controller (task 5.1) can check that the detector notices.
//
//	GET    /admin/faults   the faults in force
//	PUT    /admin/faults   {"error_rate", "latency_ms", "leak_mb_per_s", "duration_s"}
//	DELETE /admin/faults   all off; leaked memory is freed
//	POST   /admin/crash    answers 202, then the process exits at once
//
// The routes exist only when FAULT_TOKEN is set, and need "Authorization: Bearer <token>".
// They are silent: not logged, traced or counted. A fault shows only through its
// symptoms, as a real one would; the chaos controller records when it was on. Only a
// refused request is logged, as a security warning.

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"strings"
	"sync"
	"time"
)

const (
	// defaultLeakCapMB stops the leak there: a run on the laptop cannot eat all its
	// memory. In a container, the memory limit (task 3.7) is reached first.
	defaultLeakCapMB = 512
	// crashDelay leaves time to send the 202 before the process ends.
	crashDelay = 100 * time.Millisecond
)

// errInjected is what an error fault fails with. It goes through the same path as a bug.
var errInjected = errors.New("injected error (fault hook)")

// faultSettings are the faults to switch on. Zero switches one off.
type faultSettings struct {
	ErrorRate  float64 `json:"error_rate"`    // share of requests that fail with a 500
	LatencyMs  int     `json:"latency_ms"`    // added before each request is handled
	LeakMBPerS int     `json:"leak_mb_per_s"` // memory kept and never used, every second
	DurationS  *int    `json:"duration_s"`    // switch off by themselves after this
}

func (f faultSettings) validate() error {
	switch {
	case f.ErrorRate < 0 || f.ErrorRate > 1:
		return errors.New("error_rate must be a number from 0 to 1")
	case f.LatencyMs < 0 || f.LatencyMs > 60_000:
		return errors.New("latency_ms must be a whole number from 0 to 60000")
	case f.LeakMBPerS < 0 || f.LeakMBPerS > 100:
		return errors.New("leak_mb_per_s must be a whole number from 0 to 100")
	case f.DurationS != nil && (*f.DurationS < 1 || *f.DurationS > 86_400):
		return errors.New("duration_s must be a whole number from 1 to 86400, or left out")
	}
	return nil
}

// faultState is the answer of every /admin/faults request.
type faultState struct {
	ErrorRate  float64 `json:"error_rate"`
	LatencyMs  int     `json:"latency_ms"`
	LeakMBPerS int     `json:"leak_mb_per_s"`
	LeakedMB   int     `json:"leaked_mb"`
	ExpiresAt  *string `json:"expires_at"` // null: on until switched off
}

// faults holds the faults in force. Safe for concurrent use.
type faults struct {
	mu        sync.Mutex
	now       func() time.Time
	leakCapMB int
	on        faultSettings // DurationS is not used here: see expires
	expires   time.Time     // zero: until switched off
	leaked    [][]byte      // one megabyte each
}

func newFaults(now func() time.Time) *faults {
	return &faults{now: now, leakCapMB: defaultLeakCapMB}
}

// active returns the faults in force, switching them off first if their time is up.
func (f *faults) active() faultSettings {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.expireLocked()
	return f.on
}

func (f *faults) apply(settings faultSettings) faultState {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.on = faultSettings{
		ErrorRate:  settings.ErrorRate,
		LatencyMs:  settings.LatencyMs,
		LeakMBPerS: settings.LeakMBPerS,
	}
	f.expires = time.Time{}
	if settings.DurationS != nil {
		f.expires = f.now().Add(time.Duration(*settings.DurationS) * time.Second)
	}
	if settings.LeakMBPerS == 0 {
		f.leaked = nil // no leak any more: what it held is freed
	}
	return f.stateLocked()
}

func (f *faults) clear() faultState {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.clearLocked()
	return f.stateLocked()
}

func (f *faults) state() faultState {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.expireLocked()
	return f.stateLocked()
}

// grow adds one second of leak, up to the cap. The memory is allocated outside the lock,
// so requests are not held up while it is filled.
func (f *faults) grow() {
	f.mu.Lock()
	f.expireLocked()
	megabytes := min(f.on.LeakMBPerS, f.leakCapMB-len(f.leaked))
	f.mu.Unlock()
	if megabytes <= 0 {
		return
	}
	more := make([][]byte, megabytes)
	for i := range more {
		more[i] = touchedMegabyte()
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	if f.on.LeakMBPerS > 0 { // still leaking: it may have been switched off meanwhile
		f.leaked = append(f.leaked, more[:min(len(more), f.leakCapMB-len(f.leaked))]...)
	}
}

// leakLoop grows the leak once every `every` (a second in the service, the leak's unit),
// until ctx ends.
func (f *faults) leakLoop(ctx context.Context, every time.Duration) {
	ticker := time.NewTicker(every)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			f.grow()
		}
	}
}

func (f *faults) expireLocked() {
	if !f.expires.IsZero() && !f.now().Before(f.expires) {
		f.clearLocked()
	}
}

func (f *faults) clearLocked() {
	f.on = faultSettings{}
	f.expires = time.Time{}
	f.leaked = nil
}

func (f *faults) stateLocked() faultState {
	state := faultState{
		ErrorRate:  f.on.ErrorRate,
		LatencyMs:  f.on.LatencyMs,
		LeakMBPerS: f.on.LeakMBPerS,
		LeakedMB:   len(f.leaked),
	}
	if !f.expires.IsZero() {
		at := f.expires.UTC().Format("2006-01-02T15:04:05.000Z")
		state.ExpiresAt = &at
	}
	return state
}

// touchedMegabyte is a megabyte with every memory page written, so that it really
// occupies memory (an untouched allocation may not).
func touchedMegabyte() []byte {
	b := make([]byte, 1<<20)
	for i := 0; i < len(b); i += 4096 {
		b[i] = 1
	}
	return b
}

// readBodyFirst reads the request body (up to maxBodyBytes) ahead of the handler and puts
// it back. Go's server notices a caller that hangs up only once the body has been read:
// without this, a latency fault would wait its whole time for a caller long gone, and the
// handler would then authorize a payment that nobody hears about.
func readBodyFirst(r *http.Request) {
	read, _ := io.ReadAll(io.LimitReader(r.Body, maxBodyBytes+1)) // a read error comes back below
	r.Body = struct {
		io.Reader
		io.Closer
	}{io.MultiReader(bytes.NewReader(read), r.Body), r.Body}
}

// withFaults applies the faults in force before h: first the latency, then perhaps an
// error. Only the shop's routes are wrapped, not the probe, /metrics or unknown routes.
func (s *server) withFaults(h http.HandlerFunc) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		on := s.faults.active()
		if on.LatencyMs > 0 {
			readBodyFirst(r)
			timer := time.NewTimer(time.Duration(on.LatencyMs) * time.Millisecond)
			select {
			case <-timer.C:
			case <-r.Context().Done(): // the caller gave up; the handler will notice
			}
			timer.Stop()
		}
		if on.ErrorRate > 0 && s.random() < on.ErrorRate {
			internalError(w, r, errValue(errInjected))
			return
		}
		h(w, r)
	})
}

// adminRoutes are the fault hooks, behind the token.
func (s *server) adminRoutes() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /admin/faults", func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, http.StatusOK, s.faults.state())
	})
	mux.HandleFunc("PUT /admin/faults", s.putFaults)
	mux.HandleFunc("DELETE /admin/faults", func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, http.StatusOK, s.faults.clear())
	})
	mux.HandleFunc("POST /admin/crash", s.crash)
	mux.HandleFunc("/admin/", notFoundRoute)
	return s.requireToken(mux)
}

func (s *server) putFaults(w http.ResponseWriter, r *http.Request) {
	var settings faultSettings
	// Strict: a misspelt field ("latency") is refused, not ignored.
	decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<16))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&settings); err != nil {
		message := "the body is not a valid fault setting: " + strings.TrimPrefix(err.Error(), "json: ")
		problem(w, http.StatusBadRequest, "invalid_request", message)
		return
	}
	if err := settings.validate(); err != nil {
		problem(w, http.StatusBadRequest, "invalid_request", err.Error())
		return
	}
	writeJSON(w, http.StatusOK, s.faults.apply(settings))
}

// crash answers, then ends the process without a word, as a real crash would.
func (s *server) crash(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusAccepted, map[string]string{"status": "crashing"})
	time.AfterFunc(crashDelay, func() { s.exit(1) })
}

// requireToken lets through only requests with "Authorization: Bearer <FAULT_TOKEN>".
// Both sides are hashed first, so the comparison takes the same time whatever the length.
func (s *server) requireToken(next http.Handler) http.Handler {
	want := sha256.Sum256([]byte(s.cfg.faultToken))
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		reason := ""
		given, isBearer := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
		if got := sha256.Sum256([]byte(given)); !isBearer || given == "" {
			reason = "no_token"
		} else if subtle.ConstantTimeCompare(got[:], want[:]) != 1 {
			reason = "wrong_token"
		}
		if reason != "" {
			ctx := r.Context()
			s.logger.WarnContext(ctx, "admin request refused",
				"method", r.Method, "path", r.URL.Path, "reason", reason)
			w.Header().Set("WWW-Authenticate", `Bearer realm="shop-admin"`)
			problem(w, http.StatusUnauthorized, "unauthorized", "a valid admin token is required")
			return
		}
		next.ServeHTTP(w, r)
	})
}
