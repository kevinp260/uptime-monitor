package scheduler

import (
	"context"
	"errors"
	"io"
	"log/slog"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/kevinp260/uptime-monitor/agent/internal/api"
)

// These tests use real time with short intervals, so each takes about a second.
// Run them with the race detector: go test -race ./internal/scheduler/

type recorder struct {
	mu        sync.Mutex
	checks    map[int]int
	submitted []api.Result
	batches   int
}

func newRecorder() *recorder { return &recorder{checks: map[int]int{}} }

func (rec *recorder) check(ctx context.Context, m api.Monitor) api.Result {
	rec.mu.Lock()
	rec.checks[m.ID]++
	n := rec.checks[m.ID]
	rec.mu.Unlock()
	return api.Result{CheckID: string(rune('A'+m.ID)) + string(rune('0'+n)), MonitorID: m.ID, Success: true}
}

func (rec *recorder) submit(ctx context.Context, rs []api.Result) error {
	rec.mu.Lock()
	defer rec.mu.Unlock()
	rec.submitted = append(rec.submitted, rs...)
	rec.batches++
	return nil
}

func (rec *recorder) count(id int) int {
	rec.mu.Lock()
	defer rec.mu.Unlock()
	return rec.checks[id]
}

func quiet() *slog.Logger { return slog.New(slog.NewTextHandler(io.Discard, nil)) }

// runFor starts r.Run, waits d, cancels, and fails if Run does not return promptly.
func runFor(t *testing.T, r *Runner, d time.Duration, during func()) {
	t.Helper()
	ctx, cancel := context.WithCancel(context.Background())
	errc := make(chan error, 1)
	go func() { errc <- r.Run(ctx) }()
	if during != nil {
		during()
	}
	time.Sleep(d)
	cancel()
	select {
	case err := <-errc:
		if err != nil {
			t.Errorf("Run returned %v, want nil", err)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("Run did not return after the context was cancelled")
	}
}

func TestRunnerChecksOnScheduleAndSubmits(t *testing.T) {
	rec := newRecorder()
	r := &Runner{Check: rec.check, Submit: rec.submit, Tick: 10 * time.Millisecond, SubmitEvery: 50 * time.Millisecond, Logger: quiet()}
	r.SetMonitors([]api.Monitor{mon(1, 1), mon(2, 1), mon(3, 1)})
	runFor(t, r, 1300*time.Millisecond, nil)

	for id := 1; id <= 3; id++ {
		if got := rec.count(id); got != 2 {
			t.Errorf("monitor %d checked %d times in 1.3s with a 1s interval, want 2", id, got)
		}
	}
	rec.mu.Lock()
	defer rec.mu.Unlock()
	if len(rec.submitted) != 6 {
		t.Errorf("submitted %d results, want all 6", len(rec.submitted))
	}
	if rec.batches < 2 {
		t.Errorf("results should be sent in several batches while running, got %d", rec.batches)
	}
}

func TestRunnerLimitsConcurrency(t *testing.T) {
	var running, peak atomic.Int32
	var checked atomic.Int32
	r := &Runner{
		Concurrency: 2,
		Tick:        10 * time.Millisecond,
		Logger:      quiet(),
		Submit:      func(context.Context, []api.Result) error { return nil },
		Check: func(ctx context.Context, m api.Monitor) api.Result {
			now := running.Add(1)
			for {
				old := peak.Load()
				if now <= old || peak.CompareAndSwap(old, now) {
					break
				}
			}
			time.Sleep(100 * time.Millisecond)
			running.Add(-1)
			checked.Add(1)
			return api.Result{CheckID: "x", MonitorID: m.ID}
		},
	}
	r.SetMonitors([]api.Monitor{mon(1, 60), mon(2, 60), mon(3, 60), mon(4, 60), mon(5, 60), mon(6, 60)})
	runFor(t, r, 500*time.Millisecond, nil)
	if peak.Load() > 2 {
		t.Errorf("%d checks ran at once, Concurrency is 2", peak.Load())
	}
	if checked.Load() != 6 {
		t.Errorf("checked %d of 6 monitors in 500ms (3 rounds of 2 x 100ms)", checked.Load())
	}
}

func TestRunnerNeverOverlapsOneMonitor(t *testing.T) {
	var running atomic.Int32
	var overlaps, calls atomic.Int32
	r := &Runner{
		Tick:   10 * time.Millisecond,
		Logger: quiet(),
		Submit: func(context.Context, []api.Result) error { return nil },
		Check: func(ctx context.Context, m api.Monitor) api.Result {
			calls.Add(1)
			if running.Add(1) > 1 {
				overlaps.Add(1)
			}
			select { // slower than the 1s interval
			case <-time.After(1500 * time.Millisecond):
			case <-ctx.Done():
			}
			running.Add(-1)
			return api.Result{CheckID: "x", MonitorID: m.ID}
		},
	}
	r.SetMonitors([]api.Monitor{mon(1, 1)})
	runFor(t, r, 2200*time.Millisecond, nil)
	if overlaps.Load() > 0 {
		t.Errorf("a monitor's next check started while the previous one was still running")
	}
	if calls.Load() != 2 {
		t.Errorf("Check called %d times, want 2: at 0s, then as soon as the first one finished at 1.5s", calls.Load())
	}
}

func TestRunnerRetriesFailedSubmits(t *testing.T) {
	rec := newRecorder()
	var attempts atomic.Int32
	r := &Runner{
		Check:       rec.check,
		Tick:        10 * time.Millisecond,
		SubmitEvery: 40 * time.Millisecond,
		Logger:      quiet(),
		Submit: func(ctx context.Context, rs []api.Result) error {
			if attempts.Add(1) <= 3 {
				return errors.New("server unreachable")
			}
			return rec.submit(ctx, rs)
		},
	}
	r.SetMonitors([]api.Monitor{mon(1, 1), mon(2, 1)})
	runFor(t, r, 400*time.Millisecond, nil)
	rec.mu.Lock()
	defer rec.mu.Unlock()
	if len(rec.submitted) != 2 {
		t.Errorf("after failures, %d results were delivered, want both", len(rec.submitted))
	}
	seen := map[string]bool{}
	for _, res := range rec.submitted {
		if seen[res.CheckID] {
			t.Errorf("result %s delivered twice", res.CheckID)
		}
		seen[res.CheckID] = true
	}
}

func TestRunnerFlushesOnShutdown(t *testing.T) {
	rec := newRecorder()
	r := &Runner{Check: rec.check, Submit: rec.submit, Tick: 10 * time.Millisecond, SubmitEvery: time.Hour, Logger: quiet()}
	r.SetMonitors([]api.Monitor{mon(1, 60), mon(2, 60)})
	runFor(t, r, 150*time.Millisecond, nil)
	rec.mu.Lock()
	defer rec.mu.Unlock()
	if len(rec.submitted) != 2 {
		t.Errorf("buffered results must be sent when stopping, got %d", len(rec.submitted))
	}
}

func TestRunnerDiscardsChecksCutShortByShutdown(t *testing.T) {
	rec := newRecorder()
	r := &Runner{
		Tick:        10 * time.Millisecond,
		SubmitEvery: time.Hour,
		Logger:      quiet(),
		Submit:      rec.submit,
		Check: func(ctx context.Context, m api.Monitor) api.Result {
			<-ctx.Done() // still running when the agent stops
			return api.Result{CheckID: "cut", MonitorID: m.ID, ErrorType: "UNKNOWN_ERROR", ErrorMessage: "context canceled"}
		},
	}
	r.SetMonitors([]api.Monitor{mon(1, 60)})
	runFor(t, r, 100*time.Millisecond, nil)
	rec.mu.Lock()
	defer rec.mu.Unlock()
	if len(rec.submitted) != 0 {
		t.Errorf("a check interrupted by shutdown is not a real failure and must not be sent: %+v", rec.submitted)
	}
}

func TestRunnerPicksUpMonitorChanges(t *testing.T) {
	rec := newRecorder()
	r := &Runner{Check: rec.check, Submit: rec.submit, Tick: 10 * time.Millisecond, Logger: quiet()}
	r.SetMonitors([]api.Monitor{mon(1, 60)})
	runFor(t, r, 300*time.Millisecond, func() {
		time.Sleep(100 * time.Millisecond)
		r.SetMonitors([]api.Monitor{mon(2, 60)}) // monitor 1 removed, 2 added
	})
	if rec.count(1) != 1 || rec.count(2) != 1 {
		t.Errorf("checks: monitor 1 = %d (want 1, before removal), monitor 2 = %d (want 1)", rec.count(1), rec.count(2))
	}
}
