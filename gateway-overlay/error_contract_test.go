package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestErrorContractStageMapping(t *testing.T) {
	cases := map[string]string{
		"method_not_allowed":          "routing",
		"read_error":                  "body_read",
		"invalid_json":                "request_validation",
		"model_disabled":              "model_gate",
		"model_account_disabled":      "model_gate",
		"no_auth":                     "auth",
		"invalid_api_key":             "auth",
		"probe_local_only":            "auth",
		"no_account":                  "account_selection",
		"no_enabled_account":          "account_selection",
		"no_available_account":        "account_selection",
		"all_accounts_cooldown":       "account_selection",
		"model_rate_limited":          "upstream_rate_limit",
		"model_requires_quota":        "upstream_quota",
		"account_restricted":          "permission",
		"concurrent_wait_canceled":    "concurrency",
		"upstream_network_error":      "upstream",
		"upstream_stream_interrupted": "upstream",
		"upstream_stream_incomplete":  "upstream",
		"stream_replay_failed":        "upstream",
		"streaming_unsupported":       "stream_setup",
		"aggregate_error":             "aggregate",
		"translate_error":             "translate",
		"encode_error":                "encode",
		"internal_error":              "internal",
		"something_new":               "unknown",
	}
	for errType, want := range cases {
		if got := errorStageFor(errType); got != want {
			t.Errorf("errorStageFor(%q)=%q, want %q", errType, got, want)
		}
	}
}

func TestErrorContractRetryableMapping(t *testing.T) {
	retryable := []string{"upstream_network_error", "aggregate_error", "model_rate_limited",
		"all_accounts_cooldown", "no_available_account", "no_enabled_account", "concurrent_wait_canceled"}
	for _, errType := range retryable {
		if !errorRetryable(errType, http.StatusServiceUnavailable) {
			t.Errorf("errorRetryable(%q)=false, want true", errType)
		}
	}
	permanent := []string{"no_auth", "invalid_api_key", "authentication_error", "model_disabled",
		"model_account_disabled", "account_restricted", "permission_error", "probe_local_only",
		"model_requires_quota", "invalid_json", "read_error", "method_not_allowed"}
	for _, errType := range permanent {
		if errorRetryable(errType, http.StatusServiceUnavailable) {
			t.Errorf("errorRetryable(%q)=true, want false", errType)
		}
	}
	if !errorRetryable("unknown_type", http.StatusBadGateway) {
		t.Error("unknown type with 502 should be retryable")
	}
	if !errorRetryable("unknown_type", http.StatusTooManyRequests) {
		t.Error("unknown type with 429 should be retryable")
	}
	if errorRetryable("unknown_type", http.StatusBadRequest) {
		t.Error("unknown type with 400 should not be retryable")
	}
}

func TestErrorContractWriteOpenAIErrorShape(t *testing.T) {
	r := httptest.NewRequest(http.MethodPost, "/v1/chat/completions", nil)
	w := httptest.NewRecorder()
	writeOpenAIErrorWithRequest(w, r, http.StatusServiceUnavailable, "all_accounts_cooldown", "全部账号冷却中")
	if w.Code != http.StatusServiceUnavailable {
		t.Fatalf("status=%d, want 503", w.Code)
	}
	if ct := w.Header().Get("Content-Type"); ct != "application/json" {
		t.Errorf("Content-Type=%q", ct)
	}
	var body map[string]map[string]any
	if err := json.Unmarshal(w.Body.Bytes(), &body); err != nil {
		t.Fatalf("decode: %v", err)
	}
	e, ok := body["error"]
	if !ok {
		t.Fatal("missing error object")
	}
	if e["message"] != "全部账号冷却中" {
		t.Errorf("message=%v", e["message"])
	}
	if e["type"] != "all_accounts_cooldown" {
		t.Errorf("type=%v", e["type"])
	}
	// OpenAI 兼容字段保持不变
	if e["code"] != float64(http.StatusServiceUnavailable) {
		t.Errorf("code=%v", e["code"])
	}
	for _, key := range []string{"request_id", "error_code", "stage", "retryable", "elapsed_ms"} {
		if _, ok := e[key]; !ok {
			t.Errorf("missing contract field %q", key)
		}
	}
	if e["error_code"] != "all_accounts_cooldown" {
		t.Errorf("error_code=%v", e["error_code"])
	}
	if e["stage"] != "account_selection" {
		t.Errorf("stage=%v", e["stage"])
	}
	if e["retryable"] != true {
		t.Errorf("retryable=%v", e["retryable"])
	}
	if e["request_id"] != "" {
		t.Errorf("request_id=%v, want empty without debug context", e["request_id"])
	}
}

func TestErrorContractAnthropicShapeKeepsEnvelope(t *testing.T) {
	r := httptest.NewRequest(http.MethodPost, "/v1/messages", nil)
	w := httptest.NewRecorder()
	writeAnthropicErrorWithRequest(w, r, http.StatusTooManyRequests, "rate_limit_error", "all_accounts_cooldown", "冷却中")
	if w.Code != http.StatusTooManyRequests {
		t.Fatalf("status=%d, want 429", w.Code)
	}
	var body map[string]any
	if err := json.Unmarshal(w.Body.Bytes(), &body); err != nil {
		t.Fatalf("decode: %v", err)
	}
	if body["type"] != "error" {
		t.Errorf("envelope type=%v, want error", body["type"])
	}
	e, ok := body["error"].(map[string]any)
	if !ok {
		t.Fatal("missing error object")
	}
	// Anthropic 协议翻译类型保持不变
	if e["type"] != "rate_limit_error" {
		t.Errorf("error.type=%v", e["type"])
	}
	if e["message"] != "冷却中" {
		t.Errorf("message=%v", e["message"])
	}
	// 内部分类不被协议翻译覆盖
	if e["error_code"] != "all_accounts_cooldown" {
		t.Errorf("error_code=%v", e["error_code"])
	}
	if e["stage"] != "account_selection" {
		t.Errorf("stage=%v", e["stage"])
	}
	if e["retryable"] != true {
		t.Errorf("retryable=%v", e["retryable"])
	}
}

func TestErrorContractAnthropicEmptyInternalCodeFallsBack(t *testing.T) {
	r := httptest.NewRequest(http.MethodPost, "/v1/messages", nil)
	w := httptest.NewRecorder()
	writeAnthropicErrorWithRequest(w, r, http.StatusBadRequest, "invalid_request_error", "", "bad json")
	var body map[string]any
	if err := json.Unmarshal(w.Body.Bytes(), &body); err != nil {
		t.Fatalf("decode: %v", err)
	}
	e := body["error"].(map[string]any)
	if e["error_code"] != "invalid_request_error" {
		t.Errorf("error_code=%v", e["error_code"])
	}
	if e["stage"] != "request_validation" {
		t.Errorf("stage=%v", e["stage"])
	}
	if e["retryable"] != false {
		t.Errorf("retryable=%v", e["retryable"])
	}
}

func TestErrorContractRetryBudgetSummary(t *testing.T) {
	budget := &requestRetryBudget{
		upstreamAttemptsUsed: 2, upstreamAttemptsMax: 3, streamReplaysUsed: 1, streamReplaysMax: 1,
	}
	snapshot := budget.snapshot()
	budget.upstreamAttemptsUsed++
	if snapshot.UpstreamAttemptsUsed != 2 || snapshot.UpstreamAttemptsMax != 3 ||
		snapshot.StreamReplaysUsed != 1 || snapshot.StreamReplaysMax != 1 {
		t.Errorf("unexpected retry budget snapshot: %+v", snapshot)
	}
}
