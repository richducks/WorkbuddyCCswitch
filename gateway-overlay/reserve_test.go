package main

import (
	"os"
	"path/filepath"
	"testing"
)

func lookupRuleForTest(t *testing.T, name string) reserveRule {
	t.Helper()
	reserveConfig.mu.Lock()
	defer reserveConfig.mu.Unlock()
	return reserveConfig.ruleForLocked(name)
}

func TestReserveStoreHotReloadsOnMtimeChange(t *testing.T) {
	chdirTemp(t)
	if err := os.WriteFile("reserve.json", []byte(`{"a.json": 120, "nested/b.json": 30, "zero.json": 0, "hv.json": {"floor": 21, "trigger": 28}, "hv-no-trigger.json": {"floor": 21}, "hv-bad.json": {"floor": 21, "trigger": 5}}`), 0o600); err != nil {
		t.Fatal(err)
	}
	reserveConfig = &reserveStore{mtime: -2, reserves: map[string]reserveRule{}, blocked: map[string]bool{}}
	if got := reserveFor("a.json"); got != 120 {
		t.Fatalf("a.json reserve = %v, want 120", got)
	}
	// 嵌套路径写入的键按文件名归一化。
	if got := reserveFor("b.json"); got != 30 {
		t.Fatalf("b.json reserve = %v, want 30", got)
	}
	// 显式写入的 0（不保留）保留在配置里。
	if got := reserveFor("zero.json"); got != 0 {
		t.Fatalf("zero.json reserve = %v, want 0", got)
	}
	// 未设置账号的默认规则：floor=300、trigger=1000。
	if rule := lookupRuleForTest(t, "c.json"); rule.floor != 300 || rule.trigger != 1000 {
		t.Fatalf("default rule = %+v, want floor 300 trigger 1000", rule)
	}
	// 变频格式：floor/trigger 各自生效。
	if rule := lookupRuleForTest(t, "hv.json"); rule.floor != 21 || rule.trigger != 28 {
		t.Fatalf("hv.json rule = %+v, want floor 21 trigger 28", rule)
	}
	// 缺省 trigger 视为 floor（无滞回）；trigger 低于 floor 时按 floor 处理。
	if rule := lookupRuleForTest(t, "hv-no-trigger.json"); rule.floor != 21 || rule.trigger != 21 {
		t.Fatalf("hv-no-trigger.json rule = %+v, want floor=trigger=21", rule)
	}
	if rule := lookupRuleForTest(t, "hv-bad.json"); rule.floor != 21 || rule.trigger != 21 {
		t.Fatalf("hv-bad.json rule = %+v, want trigger clamped to floor 21", rule)
	}
	// 文件消失后配置清空，回到默认值。
	if err := os.Remove("reserve.json"); err != nil {
		t.Fatal(err)
	}
	if got := reserveFor("a.json"); got != defaultReserveFloor {
		t.Fatalf("after remove a.json reserve = %v, want %v", got, defaultReserveFloor)
	}
}

func TestReserveBlockedSkipsAccountBelowReserve(t *testing.T) {
	chdirTemp(t)
	if err := os.WriteFile("reserve.json", []byte(`{"a.json": 120, "zero.json": 0}`), 0o600); err != nil {
		t.Fatal(err)
	}
	reserveConfig = &reserveStore{mtime: -2, reserves: map[string]reserveRule{}, blocked: map[string]bool{}}

	if reserveBlocked(nil) {
		t.Fatal("nil account must not block")
	}
	// 存储值 120：剩余 50 低于保留额度，阻断；等于 120 不阻断。
	below := &Account{Path: filepath.Join("accounts", "a.json"), QuotaKnown: true, QuotaRemaining: 50}
	if !reserveBlocked(below) {
		t.Fatal("remaining 50 < reserve 120 must block")
	}
	equal := &Account{Path: filepath.Join("accounts", "a.json"), QuotaKnown: true, QuotaRemaining: 120}
	if reserveBlocked(equal) {
		t.Fatal("remaining == reserve must not block")
	}
	// 显式 0（不保留）：不阻断。
	kept := &Account{Path: "zero.json", QuotaKnown: true, QuotaRemaining: 1}
	if reserveBlocked(kept) {
		t.Fatal("reserve 0 must not block")
	}
	// 未自定义：默认 floor=300、trigger=1000（滞回），200 阻断、1100 不阻断。
	unset200 := &Account{Path: "unset.json", QuotaKnown: true, QuotaRemaining: 200}
	if !reserveBlocked(unset200) {
		t.Fatal("remaining 200 < default floor 300 must block")
	}
	unset1100 := &Account{Path: "unset.json", QuotaKnown: true, QuotaRemaining: 1100}
	if reserveBlocked(unset1100) {
		t.Fatal("remaining 1100 >= default trigger 1000 must not block")
	}
	// 额度未知或无限额度时不生效。
	unknown := &Account{Path: "a.json", QuotaKnown: false, QuotaRemaining: 50}
	if reserveBlocked(unknown) {
		t.Fatal("quota unknown must not block")
	}
	unlimited := &Account{Path: "a.json", QuotaKnown: true, QuotaUnlimited: true, QuotaRemaining: 50}
	if reserveBlocked(unlimited) {
		t.Fatal("quota unlimited must not block")
	}
}

// 变频滞回：跌破 floor 暂扣，灰区维持上一状态，补回到 trigger 解除（空调式启停）。
func TestReserveBlockedHysteresis(t *testing.T) {
	chdirTemp(t)
	if err := os.WriteFile("reserve.json", []byte(`{"a.json": {"floor": 21, "trigger": 28}}`), 0o600); err != nil {
		t.Fatal(err)
	}
	reserveConfig = &reserveStore{mtime: -2, reserves: map[string]reserveRule{}, blocked: map[string]bool{}}
	acc := func(remaining float64) *Account {
		return &Account{Path: "a.json", QuotaKnown: true, QuotaRemaining: remaining}
	}
	if reserveBlocked(acc(30)) {
		t.Fatal("remaining >= trigger 28 must not block")
	}
	if reserveBlocked(acc(25)) {
		t.Fatal("gray band must keep previous state (not blocked)")
	}
	if !reserveBlocked(acc(20)) {
		t.Fatal("remaining < floor 21 must block")
	}
	if !reserveBlocked(acc(25)) {
		t.Fatal("gray band must keep previous state (still blocked, hysteresis)")
	}
	if !reserveBlocked(acc(21)) {
		t.Fatal("remaining == floor 21 must stay blocked (resume needs trigger)")
	}
	if reserveBlocked(acc(28)) {
		t.Fatal("remaining >= trigger 28 must unblock")
	}
	if reserveBlocked(acc(25)) {
		t.Fatal("gray band after unblock must stay unblocked")
	}
}
