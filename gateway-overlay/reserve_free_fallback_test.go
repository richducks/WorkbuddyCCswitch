package main

import (
	"testing"
	"time"
)

func TestReserveFreeFallback(t *testing.T) {
	chdirTemp(t)
	oldAccounts := accounts
	oldReserve := reserveConfig
	oldFilters := modelAccountFilters
	t.Cleanup(func() {
		accountMu.Lock()
		accounts = oldAccounts
		accountMu.Unlock()
		reserveConfig = oldReserve
		modelAccountFilterMu.Lock()
		modelAccountFilters = oldFilters
		modelAccountFilterMu.Unlock()
	})
	reserveConfig = &reserveStore{mtime: -2, reserves: map[string]reserveRule{}, blocked: map[string]bool{}}
	modelAccountFilterMu.Lock()
	modelAccountFilters = map[string]modelAccountFileRule{}
	modelAccountFilterMu.Unlock()
	a := &Account{Path: "reserve-a.json", QuotaKnown: true, QuotaRemaining: 25, ModelStates: map[string]*modelRuntimeState{
		"free": {CostClass: modelCostFree}, "paid": {CostClass: modelCostPaid},
	}}
	b := &Account{Path: "reserve-b.json", QuotaKnown: true, QuotaRemaining: 30, ModelStates: map[string]*modelRuntimeState{
		"free": {CostClass: modelCostPaid},
	}}
	accountMu.Lock()
	accounts = []*Account{a, b}
	accountMu.Unlock()
	if got := reserveFreeFallback("paid"); got != "free" {
		t.Fatalf("fallback = %q, want measured free", got)
	}
	if allowed, _ := modelAccountAllowed("paid", a, accounts); allowed {
		t.Fatal("paid model must not spend reserved credits")
	}
	if allowed, reason := modelAccountAllowed("free", a, accounts); !allowed {
		t.Fatalf("known free model on its measured account blocked: %s", reason)
	}
	if allowed, _ := modelAccountAllowed("free", b, accounts); allowed {
		t.Fatal("other account's paid verdict cannot bypass reserve")
	}
	if got := reserveFreeFallback("free"); got != "" {
		t.Fatalf("already free should not be substituted: %q", got)
	}
	// 默认滞回：补到触发消耗值才算真正恢复可用（只到 floor+1 仍处于暂扣状态）。
	b.QuotaRemaining = defaultReserveTrigger
	if got := reserveFreeFallback("paid"); got != "" {
		t.Fatalf("available paid credit must keep requested model: %q", got)
	}
	b.QuotaRemaining = 30
	a.ModelStates["free"].CooldownUntil = time.Now().Add(time.Hour)
	if got := reserveFreeFallback("paid"); got != "" {
		t.Fatalf("cooling free model should not substitute: %q", got)
	}
	a.ModelStates["free"].CooldownUntil = time.Time{}
	modelAccountFilterMu.Lock()
	modelAccountFilters = map[string]modelAccountFileRule{"free": {block: map[string]bool{"reserve-a.json": true}}}
	modelAccountFilterMu.Unlock()
	if got := reserveFreeFallback("paid"); got != "" {
		t.Fatalf("account policy must block free substitution: %q", got)
	}
}
