package main

import (
	"net/http/httptest"
	"path/filepath"
	"testing"
)

// observeModelCredit 完成一次「实测积分→本地余额投影」扣减。
func projectSpend(t *testing.T, acc *Account, credit float64) {
	t.Helper()
	req := httptest.NewRequest("POST", "/v1/chat/completions", nil)
	observeModelCredit(req, acc, "kimi-k3-1", map[string]any{"credit": credit, "total_tokens": 2000}, 0)
}

func TestReserveCreditProjectionTracksObservedSpend(t *testing.T) {
	acc := &Account{Path: filepath.Join("accounts", "burst.json"), QuotaKnown: true, QuotaRemaining: 128.04}

	projectSpend(t, acc, 45.5)
	if diff := acc.QuotaRemaining - 82.54; diff < -1e-9 || diff > 1e-9 {
		t.Fatalf("remaining after 45.5 spend = %v, want ~82.54 (float64 tolerance)", acc.QuotaRemaining)
	}
	// 投影跌破默认保留额度 100 后闸门立即生效；修复前闸门只能等到
	// 5 分钟后的上游刷新才知道余额已经穿了线。
	if !reserveBlocked(acc) {
		t.Fatal("projected remaining 82.54 below default reserve 100 must block")
	}

	// 投影不允许出现负数。
	projectSpend(t, acc, 500)
	if acc.QuotaRemaining != 0 {
		t.Fatalf("remaining must clamp at 0, got %v", acc.QuotaRemaining)
	}
}

func TestReserveCreditProjectionSkipsUnknownUnlimitedAndFree(t *testing.T) {
	req := httptest.NewRequest("POST", "/v1/chat/completions", nil)
	usage := map[string]any{"credit": 10.0, "total_tokens": 2000}

	// 额度未知：没有可信基准，不能凭空制造余额。
	unknown := &Account{Path: "unknown.json", QuotaKnown: false, QuotaRemaining: 200}
	observeModelCredit(req, unknown, "kimi-k3-1", usage, 0)
	if unknown.QuotaRemaining != 200 {
		t.Fatalf("quota unknown must not decrement, got %v", unknown.QuotaRemaining)
	}

	// 不限量（企业 limitNum=-1）：余额语义不同，不参与投影。
	unlimited := &Account{Path: "unlimited.json", QuotaKnown: true, QuotaUnlimited: true, QuotaRemaining: 200}
	observeModelCredit(req, unlimited, "kimi-k3-1", usage, 0)
	if unlimited.QuotaRemaining != 200 {
		t.Fatalf("quota unlimited must not decrement, got %v", unlimited.QuotaRemaining)
	}

	// 免费模型（实测 credit=0）：不消耗积分。
	free := &Account{Path: "free.json", QuotaKnown: true, QuotaRemaining: 200}
	observeModelCredit(req, free, "glm-5.3-flash", map[string]any{"credit": 0.0, "total_tokens": modelFreeMinTokens}, 0)
	if free.QuotaRemaining != 200 {
		t.Fatalf("free model must not decrement, got %v", free.QuotaRemaining)
	}
}
