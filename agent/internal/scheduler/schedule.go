// Package scheduler decides when each monitor is checked and batches the results.
//
// MILESTONE 5: Schedule and Buffer.   go test ./internal/scheduler/ -run 'Test(Buffer|Take|New|Running|Keeps|Update)'
// MILESTONE 6: Runner.                go test -race ./internal/scheduler/
//
// Schedule and Buffer are plain data structures with no goroutines and no clock of
// their own (you pass "now" in), so they are easy to test. Runner is the concurrent
// part that uses them.
package scheduler

import (
	"time"

	"github.com/kevinp260/uptime-monitor/agent/internal/api"
)

type entry struct {
	monitor api.Monitor
	next    time.Time // when the next check is due
	running bool      // a check is in progress; never start a second one
}

// Schedule tracks when each monitor is next due. It is not safe for concurrent use:
// only the Runner's main loop touches it.
type Schedule struct {
	entries map[int]*entry // by monitor ID
}

// NewSchedule returns an empty schedule. GIVEN.
func NewSchedule() *Schedule {
	return &Schedule{entries: map[int]*entry{}}
}

// Update replaces the set of monitors (from a fresh server config).
//   - New monitors are due immediately (next = now).
//   - Removed monitors are forgotten (delete from the map).
//   - Existing monitors keep their timing, except that a changed interval makes the
//     monitor due immediately so the new interval takes effect.
//   - The stored monitor is always replaced, so URL or setting changes apply to the
//     next check.
func (s *Schedule) Update(monitors []api.Monitor, now time.Time) {
	// TODO(milestone 5)
}

// Due returns the monitors whose check time has come (next <= now) and that are not
// already running, sorted by ID (sort.Slice). Mark each returned monitor running and
// move its next time forward by whole intervals until it is after now:
//
//	for !e.next.After(now) { e.next = e.next.Add(interval) }
//
// Keeping the original rhythm (instead of now+interval) stops slow loops from
// drifting the schedule, and skipping missed slots avoids a burst of catch-up checks
// after a pause. Treat an interval of 0 as one minute so the loop always ends.
func (s *Schedule) Due(now time.Time) []api.Monitor {
	// TODO(milestone 5)
	return nil
}

// Done marks a monitor's check as finished. Ignore IDs that are no longer in the
// schedule (the monitor was removed while its check was running).
func (s *Schedule) Done(id int) {
	// TODO(milestone 5)
}

// Len is the number of monitors in the schedule.
func (s *Schedule) Len() int {
	// TODO(milestone 5)
	return 0
}
