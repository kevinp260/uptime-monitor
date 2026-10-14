package scheduler

import (
	"testing"

	"github.com/kevinp260/uptime-monitor/agent/internal/api"
)

func results(ids ...int) []api.Result {
	out := make([]api.Result, len(ids))
	for i, id := range ids {
		out[i] = api.Result{CheckID: string(rune('a' + id)), MonitorID: id}
	}
	return out
}

func monitorIDs(rs []api.Result) []int {
	out := make([]int, len(rs))
	for i, r := range rs {
		out[i] = r.MonitorID
	}
	return out
}

func TestBufferTakesOldestFirst(t *testing.T) {
	b := NewBuffer(10)
	b.Add(results(1, 2, 3)...)
	b.Add(results(4)...)
	if got := monitorIDs(b.Take(3)); !equalInts(got, []int{1, 2, 3}) {
		t.Errorf("Take(3) = %v", got)
	}
	if got := monitorIDs(b.Take(10)); !equalInts(got, []int{4}) {
		t.Errorf("Take(10) = %v", got)
	}
	if b.Len() != 0 || len(b.Take(5)) != 0 {
		t.Errorf("buffer should be empty")
	}
}

func TestBufferDropsOldestWhenFull(t *testing.T) {
	b := NewBuffer(3)
	b.Add(results(1, 2, 3, 4, 5)...)
	if b.Len() != 3 || b.Dropped() != 2 {
		t.Fatalf("Len=%d Dropped=%d, want 3 and 2", b.Len(), b.Dropped())
	}
	if got := monitorIDs(b.Take(3)); !equalInts(got, []int{3, 4, 5}) {
		t.Errorf("kept %v, want the newest [3 4 5]", got)
	}
}

func TestBufferPutBackGoesFirst(t *testing.T) {
	b := NewBuffer(5)
	b.Add(results(1, 2, 3)...)
	batch := b.Take(2)
	b.Add(results(4)...)
	b.PutBack(batch) // sending failed
	if got := monitorIDs(b.Take(10)); !equalInts(got, []int{1, 2, 3, 4}) {
		t.Errorf("after PutBack, order = %v, want [1 2 3 4]", got)
	}

	b = NewBuffer(3)
	b.Add(results(1, 2, 3)...)
	batch = b.Take(2)
	b.Add(results(4, 5)...)
	b.PutBack(batch) // 1,2 + 3,4,5 = 5 > 3: drop the oldest (1 and 2)
	if got := monitorIDs(b.Take(10)); !equalInts(got, []int{3, 4, 5}) || b.Dropped() != 2 {
		t.Errorf("got %v dropped %d, want [3 4 5] dropped 2", got, b.Dropped())
	}
}

func TestTakeReturnsACopy(t *testing.T) {
	b := NewBuffer(10)
	b.Add(results(1, 2)...)
	batch := b.Take(1)
	if len(batch) != 1 {
		t.Fatalf("Take(1) returned %d results", len(batch))
	}
	b.Add(results(3)...)
	if batch[0].MonitorID != 1 {
		t.Errorf("a taken batch must not change when the buffer changes")
	}
}
