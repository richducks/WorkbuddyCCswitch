package main

import (
	"context"
	"errors"
	"math"
	"net/http"
)

type retryBudgetKey struct{}

var errUpstreamAttemptBudgetExhausted = errors.New("upstream attempt budget exhausted")

// Model dispatch and stream replay are sequential within a handler. Recovery
// clones the request context and shares this counter with the original request.
type requestRetryBudget struct {
	upstreamAttemptsUsed int
	upstreamAttemptsMax  int
	networkRetriesUsed   int
	networkRetriesMax    int
	streamReplaysUsed    int
	streamReplaysMax     int
}

func retryBudgetFor(r *http.Request) *requestRetryBudget {
	budget, _ := r.Context().Value(retryBudgetKey{}).(*requestRetryBudget)
	return budget
}

func startModelRetryBudget(r *http.Request, allowReplay, allowRecovery bool) *requestRetryBudget {
	if budget := retryBudgetFor(r); budget != nil {
		return budget
	}
	_, _, retries := upstreamSettings()
	accountMu.Lock()
	poolSize := len(accounts)
	accountMu.Unlock()

	budget := &requestRetryBudget{}
	if allowReplay {
		budget.streamReplaysMax = 1
	}
	// The legacy retry loop grants every dispatch (initial send and each replay)
	// its own `retries` allowance, and a transport failure ends that dispatch
	// without account rotation. Sizing one shared allowance would stop a replay
	// earlier than the legacy loop did, so the quota is scaled per dispatch.
	budget.networkRetriesMax = saturatingMul(retries, 1+budget.streamReplaysMax)
	if poolSize > 0 {
		// Reserve an initial send per account per permitted dispatch, and one
		// for optional same-account recovery. The cap equals the legacy worst
		// case: dispatches × (accounts + network retries) + recovery.
		initialSends := uint64(poolSize) * uint64(1+budget.streamReplaysMax)
		if allowRecovery {
			initialSends++
		}
		// The config accepts any nonnegative int, including MaxInt.
		budget.upstreamAttemptsMax = int(min(initialSends, uint64(math.MaxInt-budget.networkRetriesMax))) + budget.networkRetriesMax
	}
	*r = *r.WithContext(context.WithValue(r.Context(), retryBudgetKey{}, budget))
	return budget
}

func (b *requestRetryBudget) canSend(networkRetry bool) bool {
	return b == nil || (b.upstreamAttemptsUsed < b.upstreamAttemptsMax &&
		(!networkRetry || b.networkRetriesUsed < b.networkRetriesMax))
}

func (b *requestRetryBudget) chargeSend(networkRetry bool) bool {
	if !b.canSend(networkRetry) {
		return false
	}
	if b != nil {
		b.upstreamAttemptsUsed++
		if networkRetry {
			b.networkRetriesUsed++
		}
	}
	return true
}

func (b *requestRetryBudget) canReplay() bool {
	return b != nil && b.streamReplaysUsed < b.streamReplaysMax && b.canSend(false)
}

type retryBudgetSnapshot struct {
	UpstreamAttemptsUsed int `json:"upstream_attempts_used"`
	UpstreamAttemptsMax  int `json:"upstream_attempts_max"`
	StreamReplaysUsed    int `json:"stream_replays_used"`
	StreamReplaysMax     int `json:"stream_replays_max"`
}

func (b *requestRetryBudget) snapshot() retryBudgetSnapshot {
	if b == nil {
		return retryBudgetSnapshot{}
	}
	return retryBudgetSnapshot{
		UpstreamAttemptsUsed: b.upstreamAttemptsUsed,
		UpstreamAttemptsMax:  b.upstreamAttemptsMax,
		StreamReplaysUsed:    b.streamReplaysUsed,
		StreamReplaysMax:     b.streamReplaysMax,
	}
}

// saturatingMul clamps at MaxInt so a MaxInt retry configuration stays an
// effectively unlimited budget instead of overflowing into a negative cap.
func saturatingMul(a, b int) int {
	if a <= 0 || b <= 0 {
		return 0
	}
	if a > math.MaxInt/b {
		return math.MaxInt
	}
	return a * b
}
