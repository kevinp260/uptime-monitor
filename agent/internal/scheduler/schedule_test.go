package scheduler

import (
	"testing"
	"time"

	"github.com/kevinp260/uptime-monitor/agent/internal/api"
)

var t0 = time.Date(2026, 10, 14, 8, 0, 0, 0, time.UTC)

func mon(id, intervalSeconds int) api.Monitor {
	return api.Monitor{ID: id, Name: "m", URL: "https://example.com/", IntervalSeconds: intervalSeconds}
}

func ids(monitors []api.Monitor) []int {
	out := make([]int, len(monitors))
	for i, m := range monitors {
		out[i] = m.ID
	}
	return out
}

func equalInts(a, b []int) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}

func TestNewMonitorsAreDueImmediatelyInIDOrder(t *testing.T) {
	s := NewSchedule()
	s.Update([]api.Monitor{mon(3, 60), mon(1, 60), mon(2, 300)}, t0)
	if s.Len() != 3 {
		t.Fatalf("Len() = %d", s.Len())
	}
	if got := ids(s.Due(t0)); !equalInts(got, []int{1, 2, 3}) {
		t.Errorf("Due = %v, want [1 2 3]", got)
	}
}

func TestRunningMonitorIsNeverReturnedTwice(t *testing.T) {
	s := NewSchedule()
	s.Update([]api.Monitor{mon(1, 60)}, t0)
	s.Due(t0)
	if got := s.Due(t0.Add(2 * time.Minute)); len(got) != 0 {
		t.Errorf("monitor 1 is still running, Due = %v", ids(got))
	}
	s.Done(1)
	if got := ids(s.Due(t0.Add(2 * time.Minute))); !equalInts(got, []int{1}) {
		t.Errorf("after Done, Due = %v, want [1]", got)
	}
}

func TestKeepsRhythmAndSkipsMissedSlots(t *testing.T) {
	s := NewSchedule()
	s.Update([]api.Monitor{mon(1, 60)}, t0)
	s.Due(t0) // next due 08:01:00
	s.Done(1)
	if got := s.Due(t0.Add(59 * time.Second)); len(got) != 0 {
		t.Errorf("not due yet at 08:00:59")
	}
	// The check slot was 08:01:00 but the loop only looked at 08:01:07 (slow tick).
	if got := ids(s.Due(t0.Add(67 * time.Second))); !equalInts(got, []int{1}) {
		t.Fatalf("due at 08:01:07, got %v", got)
	}
	s.Done(1)
	// Next slot stays on the rhythm: 08:02:00, not 08:02:07.
	if got := s.Due(t0.Add(119 * time.Second)); len(got) != 0 {
		t.Errorf("not due at 08:01:59")
	}
	if got := ids(s.Due(t0.Add(120 * time.Second))); !equalInts(got, []int{1}) {
		t.Errorf("due again at 08:02:00, got %v", got)
	}
	s.Done(1)
	// After a 10-minute pause it runs once, not ten times, then continues on the rhythm.
	if got := ids(s.Due(t0.Add(12*time.Minute + 30*time.Second))); !equalInts(got, []int{1}) {
		t.Fatalf("due after pause, got %v", got)
	}
	s.Done(1)
	if got := s.Due(t0.Add(12*time.Minute + 59*time.Second)); len(got) != 0 {
		t.Errorf("missed slots must be skipped, not caught up")
	}
	if got := ids(s.Due(t0.Add(13 * time.Minute))); !equalInts(got, []int{1}) {
		t.Errorf("next slot 08:13:00, got %v", got)
	}
}

func TestUpdate(t *testing.T) {
	s := NewSchedule()
	s.Update([]api.Monitor{mon(1, 60), mon(2, 60)}, t0)
	s.Due(t0)
	s.Done(1)
	s.Done(2)

	changed := mon(1, 60)
	changed.URL = "https://new.example.com/"
	s.Update([]api.Monitor{changed, mon(2, 300), mon(3, 60)}, t0.Add(10*time.Second))
	got := s.Due(t0.Add(10 * time.Second))
	// 1 keeps its timing (due 08:01), 2 changed interval (due now), 3 is new (due now).
	if !equalInts(ids(got), []int{2, 3}) {
		t.Fatalf("Due = %v, want [2 3]", ids(got))
	}
	got = s.Due(t0.Add(time.Minute))
	if len(got) != 1 || got[0].URL != "https://new.example.com/" {
		t.Errorf("monitor 1 must use its updated settings: %+v", got)
	}

	s.Update([]api.Monitor{mon(3, 60)}, t0.Add(2*time.Minute))
	if s.Len() != 1 {
		t.Errorf("removed monitors must be forgotten, Len() = %d", s.Len())
	}
	s.Done(1) // a check for a removed monitor finishing late must not panic
}
