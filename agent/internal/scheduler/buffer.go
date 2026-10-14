package scheduler

import "github.com/kevinp260/uptime-monitor/agent/internal/api"

// Buffer holds results waiting to be sent, oldest first, up to a maximum. When full,
// the oldest results are dropped (and counted) so a long server outage cannot use up
// all memory. Not safe for concurrent use: only the Runner's main loop touches it.
type Buffer struct {
	items   []api.Result
	max     int
	dropped int
}

// NewBuffer returns a buffer that keeps at most max results. GIVEN.
func NewBuffer(max int) *Buffer {
	return &Buffer{max: max}
}

// Add appends results, then drops the oldest ones beyond the maximum (counting them
// in dropped). Tip: write a small trim() helper; PutBack needs it too.
func (b *Buffer) Add(results ...api.Result) {
	// TODO(milestone 5)
}

// Take removes and returns up to n of the oldest results.
//
// Return a copy (make + copy), not a sub-slice of b.items: a sub-slice shares the
// same backing array, so later appends to the buffer could change a batch that is
// still being sent. TestTakeReturnsACopy checks this.
func (b *Buffer) Take(n int) []api.Result {
	// TODO(milestone 5)
	return nil
}

// PutBack returns a batch that could not be sent to the FRONT of the buffer, so it is
// retried first. If that overflows the buffer, the oldest results are dropped.
func (b *Buffer) PutBack(batch []api.Result) {
	// TODO(milestone 5)
}

// Len is the number of results waiting.
func (b *Buffer) Len() int {
	// TODO(milestone 5)
	return 0
}

// Dropped is how many results were discarded because the buffer was full.
func (b *Buffer) Dropped() int {
	// TODO(milestone 5)
	return 0
}
