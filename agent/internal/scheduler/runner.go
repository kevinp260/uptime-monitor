package scheduler

import (
	"context"
	"log/slog"
	"sync"
	"time"

	"github.com/kevinp260/uptime-monitor/agent/internal/api"
)

// CheckFunc checks one monitor. In main.go it calls check.Check.
type CheckFunc func(ctx context.Context, m api.Monitor) api.Result

// SubmitFunc sends a batch of results. In main.go it calls api.Client.SubmitResults.
// Returning an error means "not delivered, try again later".
type SubmitFunc func(ctx context.Context, results []api.Result) error

// Runner checks monitors on schedule and submits the results in batches.
type Runner struct {
	Check       CheckFunc
	Submit      SubmitFunc
	Concurrency int           // max checks at the same time (default 20)
	Tick        time.Duration // how often to look for due monitors (default 1s)
	SubmitEvery time.Duration // how often to send results (default 10s)
	BatchSize   int           // max results per request (default 500)
	BufferSize  int           // max results kept while the server is unreachable (default 10000)
	Logger      *slog.Logger  // default slog.Default()

	mu      sync.Mutex
	pending []api.Monitor // set by SetMonitors, picked up by the loop
	changed bool
}

// SetMonitors replaces the monitors to check. It is safe to call from any goroutine,
// before or while Run is running. GIVEN: the mutex makes the hand-over to Run's loop
// safe; Run picks the new list up with takeMonitors on its next tick.
func (r *Runner) SetMonitors(monitors []api.Monitor) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.pending = append([]api.Monitor(nil), monitors...)
	r.changed = true
}

// takeMonitors returns the latest list from SetMonitors and whether it changed since
// the last call. GIVEN.
func (r *Runner) takeMonitors() ([]api.Monitor, bool) {
	r.mu.Lock()
	defer r.mu.Unlock()
	monitors, changed := r.pending, r.changed
	r.changed = false
	return monitors, changed
}

// defaults fills in zero settings. GIVEN: call it at the start of Run.
func (r *Runner) defaults() {
	if r.Concurrency <= 0 {
		r.Concurrency = 20
	}
	if r.Tick <= 0 {
		r.Tick = time.Second
	}
	if r.SubmitEvery <= 0 {
		r.SubmitEvery = 10 * time.Second
	}
	if r.BatchSize <= 0 {
		r.BatchSize = 500
	}
	if r.BufferSize <= 0 {
		r.BufferSize = 10000
	}
	if r.Logger == nil {
		r.Logger = slog.Default()
	}
}

// Run checks monitors until ctx is cancelled, then shuts down cleanly and returns nil.
//
// MILESTONE 6. This is where Go's concurrency comes in. Suggested design:
//
//   - One loop goroutine (this function) owns a Schedule and a Buffer, so they need
//     no locks. Call r.defaults() first.
//   - Each due monitor's check runs in its own goroutine. A buffered channel of size
//     r.Concurrency works as a semaphore: send to take a slot, receive to free it.
//   - Finished checks report back to the loop over a channel (monitor ID + Result),
//     and the loop calls schedule.Done and buffer.Add.
//   - The loop is a `for { select { ... } }` over:
//     a time.Ticker every r.Tick   -> apply r.takeMonitors() if changed, start due checks
//     the results channel          -> Done + Add
//     a time.Ticker every r.SubmitEvery -> send the buffer in batches of r.BatchSize;
//     on error PutBack and stop until next time
//     ctx.Done()                   -> shut down (below)
//     Also run the scheduling step once before the loop, so checks start right away.
//   - Shutdown: stop starting checks, wait for running ones (sync.WaitGroup) while
//     still receiving their results (otherwise they block sending and you deadlock),
//     then try one last submit with a fresh 5-second context (the old one is
//     cancelled), log buffer.Dropped() if it is above 0, and return nil.
//   - A check that was still running when ctx was cancelled returns a bogus failure
//     ("context canceled"). That is not a real failure of the site: discard it.
//
// Run the tests with -race: it finds unsynchronised access that tests alone miss.
func (r *Runner) Run(ctx context.Context) error {
	// TODO(milestone 6)
	<-ctx.Done()
	return nil
}
