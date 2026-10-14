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

// NewBuffer returns a buffer that keeps at most max results.
func NewBuffer(max int) *Buffer {
	return &Buffer{max: max}
}

// Add appends results, dropping the oldest ones beyond the maximum.
func (b *Buffer) Add(results ...api.Result) {
	b.items = append(b.items, results...)
	b.trim()
}

// Take removes and returns up to n of the oldest results.
func (b *Buffer) Take(n int) []api.Result {
	if n > len(b.items) {
		n = len(b.items)
	}
	batch := make([]api.Result, n)
	copy(batch, b.items[:n])
	b.items = b.items[n:]
	return batch
}

// PutBack returns a batch that could not be sent to the front of the buffer, so it
// is retried first. If that overflows the buffer, the oldest results are dropped.
func (b *Buffer) PutBack(batch []api.Result) {
	items := make([]api.Result, 0, len(batch)+len(b.items))
	items = append(items, batch...)
	b.items = append(items, b.items...)
	b.trim()
}

// Len is the number of results waiting.
func (b *Buffer) Len() int { return len(b.items) }

// Dropped is how many results were discarded because the buffer was full.
func (b *Buffer) Dropped() int { return b.dropped }

func (b *Buffer) trim() {
	if extra := len(b.items) - b.max; extra > 0 {
		b.items = b.items[extra:]
		b.dropped += extra
	}
}
