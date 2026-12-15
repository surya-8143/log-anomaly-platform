package main

import "sync"

// payment is one authorized payment. Only fake data: an order ID and an amount, never
// card details.
type payment struct {
	ID          string `json:"payment_id"`
	OrderID     string `json:"order_id"`
	AmountCents int64  `json:"amount_cents"`
	Currency    string `json:"currency"`
	Status      string `json:"status"` // "authorized", then "captured"
}

// captureResult says what capturing a payment did.
type captureResult int

const (
	captured captureResult = iota
	alreadyCaptured
	notFound
)

// store keeps payments in memory, at most max of them: past that, the oldest is dropped.
// Payments are lost on restart; ADR 0016 explains why that is acceptable here.
type store struct {
	mu       sync.Mutex
	payments map[string]payment
	ring     []string // IDs in the order they were added; next is the oldest once full
	next     int
}

func newStore(maxPayments int) *store {
	return &store{payments: make(map[string]payment), ring: make([]string, 0, maxPayments)}
}

// add keeps p and returns the ID of the payment dropped to make room, or "".
func (s *store) add(p payment) (evicted string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.payments[p.ID] = p
	if len(s.ring) < cap(s.ring) {
		s.ring = append(s.ring, p.ID)
		return ""
	}
	evicted = s.ring[s.next]
	delete(s.payments, evicted)
	s.ring[s.next] = p.ID
	s.next = (s.next + 1) % len(s.ring)
	return evicted
}

func (s *store) get(id string) (payment, bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	p, ok := s.payments[id]
	return p, ok
}

// capture marks an authorized payment as captured. Capturing it again changes nothing.
func (s *store) capture(id string) (payment, captureResult) {
	s.mu.Lock()
	defer s.mu.Unlock()
	p, ok := s.payments[id]
	switch {
	case !ok:
		return payment{}, notFound
	case p.Status == "captured":
		return p, alreadyCaptured
	}
	p.Status = "captured"
	s.payments[id] = p
	return p, captured
}
