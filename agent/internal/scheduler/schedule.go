// Package scheduler decides when each monitor is checked and batches the results.
//
// Schedule and Buffer are plain data structures with no goroutines and no clock of
// their own (you pass "now" in), so they are easy to test. Runner is the concurrent
// part that uses them.
package scheduler

import (
	"sort"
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
	entries map[int]*entry
}

// NewSchedule returns an empty schedule.
func NewSchedule() *Schedule {
	return &Schedule{entries: map[int]*entry{}}
}

// Update replaces the set of monitors (from a fresh server config).
//   - New monitors are due immediately (at now).
//   - Removed monitors are forgotten.
//   - Existing monitors keep their timing, except that a changed interval makes the
//     monitor due immediately so the new interval takes effect.
//   - The stored monitor is always replaced, so URL or setting changes apply to the
//     next check.
func (s *Schedule) Update(monitors []api.Monitor, now time.Time) {
	keep := make(map[int]bool, len(monitors))
	for _, m := range monitors {
		keep[m.ID] = true
		e, ok := s.entries[m.ID]
		if !ok {
			s.entries[m.ID] = &entry{monitor: m, next: now}
			continue
		}
		if e.monitor.IntervalSeconds != m.IntervalSeconds {
			e.next = now
		}
		e.monitor = m
	}
	for id := range s.entries {
		if !keep[id] {
			delete(s.entries, id)
		}
	}
}

// Due returns the monitors whose check time has come (next <= now) and that are not
// already running, sorted by ID. Each returned monitor is marked running, and its
// next time moves forward by whole intervals until it is after now. Keeping the
// original rhythm (instead of now+interval) stops slow checks from drifting the
// schedule, and skipping missed slots avoids a burst after the agent was paused.
func (s *Schedule) Due(now time.Time) []api.Monitor {
	var due []api.Monitor
	for _, e := range s.entries {
		if e.running || e.next.After(now) {
			continue
		}
		interval := e.monitor.Interval()
		if interval <= 0 {
			interval = time.Minute
		}
		for !e.next.After(now) {
			e.next = e.next.Add(interval)
		}
		e.running = true
		due = append(due, e.monitor)
	}
	sort.Slice(due, func(i, j int) bool { return due[i].ID < due[j].ID })
	return due
}

// Done marks a monitor's check as finished. Unknown IDs (removed meanwhile) are ignored.
func (s *Schedule) Done(id int) {
	if e, ok := s.entries[id]; ok {
		e.running = false
	}
}

// Len is the number of monitors in the schedule.
func (s *Schedule) Len() int { return len(s.entries) }
