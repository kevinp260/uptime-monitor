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
// before or while Run is running.
func (r *Runner) SetMonitors(monitors []api.Monitor) {
	r.mu.Lock()
	defer r.mu.Unlock()
	r.pending = append([]api.Monitor(nil), monitors...)
	r.changed = true
}

func (r *Runner) takeMonitors() ([]api.Monitor, bool) {
	r.mu.Lock()
	defer r.mu.Unlock()
	monitors, changed := r.pending, r.changed
	r.changed = false
	return monitors, changed
}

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

type finished struct {
	id     int
	result api.Result
}

// Run blocks until ctx is cancelled. Then it stops starting new checks, waits for
// running ones, makes one last attempt (up to 5 seconds) to submit what is buffered,
// and returns nil.
//
// Design: one loop goroutine owns the Schedule and the Buffer, so they need no locks.
// Each check runs in its own goroutine; a buffered channel used as a semaphore caps
// how many run at once; finished checks report back over a channel.
func (r *Runner) Run(ctx context.Context) error {
	r.defaults()
	schedule := NewSchedule()
	buffer := NewBuffer(r.BufferSize)
	done := make(chan finished)
	slots := make(chan struct{}, r.Concurrency)
	var wg sync.WaitGroup

	tick := time.NewTicker(r.Tick)
	defer tick.Stop()
	submit := time.NewTicker(r.SubmitEvery)
	defer submit.Stop()

	start := func(m api.Monitor) {
		wg.Add(1)
		go func() {
			defer wg.Done()
			select {
			case slots <- struct{}{}:
			case <-ctx.Done():
				done <- finished{id: m.ID}
				return
			}
			result := r.Check(ctx, m)
			<-slots
			if ctx.Err() != nil {
				// Cut short by shutdown: not a real failure of the site, so discard it.
				result = api.Result{}
			}
			done <- finished{id: m.ID, result: result}
		}()
	}
	flush := func(ctx context.Context) {
		for buffer.Len() > 0 {
			batch := buffer.Take(r.BatchSize)
			if err := r.Submit(ctx, batch); err != nil {
				buffer.PutBack(batch)
				r.Logger.Warn("submitting results failed; will retry", "error", err, "waiting", buffer.Len())
				return
			}
		}
	}
	schedulePass := func(now time.Time) {
		if monitors, changed := r.takeMonitors(); changed {
			schedule.Update(monitors, now)
		}
		for _, m := range schedule.Due(now) {
			start(m)
		}
	}

	schedulePass(time.Now())
	for {
		select {
		case now := <-tick.C:
			schedulePass(now)
		case f := <-done:
			schedule.Done(f.id)
			if f.result.CheckID != "" {
				buffer.Add(f.result)
			}
		case <-submit.C:
			flush(ctx)
		case <-ctx.Done():
			// Collect running checks (they see the cancelled context and finish fast).
			go func() { wg.Wait(); close(done) }()
			for f := range done {
				if f.result.CheckID != "" {
					buffer.Add(f.result)
				}
			}
			final, cancel := context.WithTimeout(context.Background(), 5*time.Second)
			defer cancel()
			flush(final)
			if dropped := buffer.Dropped(); dropped > 0 {
				r.Logger.Warn("results were dropped because the server was unreachable for too long", "dropped", dropped)
			}
			return nil
		}
	}
}
