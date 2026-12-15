package main

import "testing"

func TestStoreCapturesOnce(t *testing.T) {
	s := newStore(10)
	s.add(payment{ID: "pay_1", Status: "authorized"})

	tests := []struct {
		id   string
		want captureResult
	}{
		{"pay_1", captured},
		{"pay_1", alreadyCaptured},
		{"pay_2", notFound},
	}
	for _, tt := range tests {
		if _, got := s.capture(tt.id); got != tt.want {
			t.Errorf("capture(%s) = %d, want %d", tt.id, got, tt.want)
		}
	}
	if p, _ := s.get("pay_1"); p.Status != "captured" {
		t.Errorf("status = %s, want captured", p.Status)
	}
}

func TestStoreDropsTheOldestWhenFull(t *testing.T) {
	s := newStore(2)
	evictions := []string{
		s.add(payment{ID: "pay_1"}),
		s.add(payment{ID: "pay_2"}),
		s.add(payment{ID: "pay_3"}), // full: pay_1 goes
		s.add(payment{ID: "pay_4"}), // then pay_2
	}

	want := []string{"", "", "pay_1", "pay_2"}
	for i := range want {
		if evictions[i] != want[i] {
			t.Errorf("add #%d dropped %q, want %q", i+1, evictions[i], want[i])
		}
	}
	for id, wantKept := range map[string]bool{"pay_1": false, "pay_2": false, "pay_3": true, "pay_4": true} {
		if _, kept := s.get(id); kept != wantKept {
			t.Errorf("%s kept = %v, want %v", id, kept, wantKept)
		}
	}
}
