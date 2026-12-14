package main

import (
	"sort"
	"time"
)

// accountModelKnownFree only trusts per-account usage evidence. A free verdict on
// another site/account cannot authorize spending this account's reserved credits.
func accountModelKnownFree(acc *Account, model string) bool {
	if acc == nil {
		return false
	}
	state := acc.ModelStates[normalizeModelName(model)]
	return state != nil && state.CostClass == modelCostFree && !state.QuotaBlocked
}

// reserveFreeFallback switches only when every otherwise eligible account is
// reserve-blocked. Never guess a free model: use observed zero-credit usage on
// an account that can actually serve it, respecting model/account policies.
func reserveFreeFallback(requested string) string {
	accountMu.Lock()
	defer accountMu.Unlock()
	if len(accounts) == 0 {
		return ""
	}
	now := time.Now()
	blocked := 0
	eligible := 0
	candidates := map[string]bool{}
	for _, acc := range accounts {
		if acc == nil || acc.Disabled || acc.CooldownUntil.After(now) || accountCheckinOnly(acc) {
			continue
		}
		// A duplicate login of a check-in-only identity is not a serving account.
		if acc.Auth != nil && acc.Auth.Account.UID != "" {
			checkinDuplicate := false
			for _, other := range accounts {
				if other != nil && other != acc && other.Auth != nil && other.Auth.Account.UID == acc.Auth.Account.UID &&
					other.Profile().Key == acc.Profile().Key && accountCheckinOnly(other) {
					checkinDuplicate = true
					break
				}
			}
			if checkinDuplicate {
				continue
			}
		}
		eligible++
		if !reserveBlocked(acc) {
			return ""
		}
		blocked++
		for model, state := range acc.ModelStates {
			if state != nil && state.CostClass == modelCostFree && !state.QuotaBlocked && !state.CooldownUntil.After(now) {
				candidates[model] = true
			}
		}
	}
	if eligible == 0 || blocked != eligible {
		return ""
	}
	if candidates[normalizeModelName(requested)] {
		return "" // The requested free model can already use its measured account.
	}
	ids := make([]string, 0, len(candidates))
	for id := range candidates {
		ids = append(ids, id)
	}
	sort.Strings(ids)
	for _, id := range ids {
		if disabled, _ := modelDisabled(id); disabled {
			continue
		}
		for _, acc := range accounts {
			if !accountModelKnownFree(acc, id) {
				continue
			}
			if allowed, _ := modelAccountAllowed(id, acc, accounts); !allowed {
				continue
			}
			if _, usable := usableForModelLocked(acc, id, now); usable {
				return id
			}
		}
	}
	return ""
}
