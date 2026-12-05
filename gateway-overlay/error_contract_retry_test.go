package main

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"math"
	"net/http"
	"net/http/httptest"
	"slices"
	"strings"
	"testing"
	"time"
)

func TestErrorContractChatReplaySharesSendBudget(t *testing.T) {
	withStreamTestAccount(t)
	sends := 0
	// retries = 1: the replay dispatch keeps its own legacy network retry, so
	// the request spends four sends against one shared budget instead of three.
	useRetryBudgetTransport(t, 1, func(req *http.Request) (*http.Response, error) {
		sends++
		switch sends {
		case 1, 3, 4:
			return nil, io.EOF // No request headers were written.
		case 2:
			return retryBudgetResponse(http.StatusOK, ": upstream heartbeat\n\n"), nil
		default:
			return retryBudgetResponse(http.StatusOK, "data: "+`{"choices":[{"delta":{"content":"unexpected retry"},"finish_reason":"stop"}]}`+"\n\ndata: [DONE]\n\n"), nil
		}
	})

	w := httptest.NewRecorder()
	handleChatCompletions(w, streamTestRequest())
	if sends != 4 {
		t.Fatalf("upstream sends = %d, want 4 (initial send, network retry, replay send, replay network retry); response = %s", sends, w.Body)
	}
	if w.Code != http.StatusOK || w.Header().Get("Content-Type") != "text/event-stream" {
		t.Fatalf("response = %d %v, want SSE with HTTP 200", w.Code, w.Header())
	}
	if strings.Contains(w.Body.String(), "[DONE]") {
		t.Fatalf("failed replay emitted [DONE]: %s", w.Body)
	}
	failure := retryBudgetError(t, w.Body.String())
	if failure["type"] != "upstream_network_error" || failure["code"] != float64(http.StatusBadGateway) || failure["retryable"] != true {
		t.Errorf("unexpected replay error: %v", failure)
	}
	assertSendBudget(t, failure, 4, 4, 1, 1)
}

func TestErrorContractReplayPreservesExactSendLimit(t *testing.T) {
	withStreamTestAccount(t)
	sends := 0
	useRetryBudgetTransport(t, math.MaxInt, func(req *http.Request) (*http.Response, error) {
		sends++
		if sends == 1 {
			return retryBudgetResponse(http.StatusOK, ": upstream heartbeat\n\n"), nil
		}
		return retryBudgetResponse(http.StatusBadGateway, "synthetic upstream failure"), nil
	})
	w := httptest.NewRecorder()
	handleChatCompletions(w, streamTestRequest())
	want := fmt.Sprintf(`"upstream_attempts_max":%d`, math.MaxInt)
	if sends != 2 || !strings.Contains(w.Body.String(), want) {
		t.Fatalf("sends = %d, expected exact limit %s in response %s", sends, want, w.Body)
	}
}

func TestErrorContractAccountSwitchSharesSendBudget(t *testing.T) {
	withStreamTestAccount(t)
	first := accounts[0]
	second := &Account{
		Path: "second-synthetic.json", Edition: "cn",
		Auth: &StoredAuth{Edition: "cn", Auth: StoredTokens{
			AccessToken: "second-synthetic", ExpiresAt: time.Now().Add(time.Hour).Unix(),
		}},
	}
	accountMu.Lock()
	oldIndex := rrIndex
	rrIndex = 0
	accounts = append(accounts, second)
	accountMu.Unlock()
	t.Cleanup(func() {
		accountMu.Lock()
		rrIndex = oldIndex
		accountMu.Unlock()
	})

	var tokens []string
	// Sends: account 1 initial (EOF) + network retry (429 → cooldown), account 2
	// initial (heartbeat, stream closes before output), then the replay dispatch
	// on account 2: initial (EOF) + its own legacy network retry (EOF).
	useRetryBudgetTransport(t, 1, func(req *http.Request) (*http.Response, error) {
		tokens = append(tokens, req.Header.Get("Authorization"))
		networkRetry := len(tokens) == 2 || len(tokens) == 5
		if req.Close != networkRetry {
			t.Errorf("send %d: Close = %t, want it only on network retries", len(tokens), req.Close)
		}
		switch len(tokens) {
		case 2:
			return retryBudgetResponse(http.StatusTooManyRequests, "synthetic rate limit"), nil
		case 3:
			return retryBudgetResponse(http.StatusOK, ": upstream heartbeat\n\n"), nil
		default:
			return nil, io.EOF
		}
	})
	w := httptest.NewRecorder()
	newAPIHandler().ServeHTTP(w, streamTestRequest())
	wantTokens := []string{"Bearer synthetic-access", "Bearer synthetic-access", "Bearer second-synthetic", "Bearer second-synthetic", "Bearer second-synthetic"}
	if !slices.Equal(tokens, wantTokens) {
		t.Fatalf("send order = %v, want %v", tokens, wantTokens)
	}
	if first.CooldownUntil.Before(time.Now()) {
		t.Error("rate-limited account did not enter cooldown")
	}
	if w.Code != http.StatusOK {
		t.Fatalf("replay failure changed stream status to %d: %s", w.Code, w.Body)
	}
	// 2 accounts × 2 dispatches (initial + replay) + 2 per-dispatch network retries.
	assertSendBudget(t, retryBudgetError(t, w.Body.String()), 5, 6, 1, 1)
}

func TestErrorContractSendBudgetOnHTTPErrorsAndTerminalStreams(t *testing.T) {
	for _, protocol := range []struct{ path, event string }{
		{"/v1/chat/completions", ""},
		{"/v1/messages", "event: error\n"},
		{"/v1/responses", "event: response.failed\n"},
	} {
		t.Run(protocol.path, func(t *testing.T) {
			withStreamTestAccount(t)
			sends := 0
			useRetryBudgetTransport(t, 0, func(req *http.Request) (*http.Response, error) {
				sends++
				if sends == 1 {
					return retryBudgetResponse(http.StatusBadGateway, "synthetic upstream failure"), nil
				}
				return retryBudgetResponse(http.StatusOK,
					"data: "+`{"choices":[{"index":0,"delta":{"content":"synthetic partial output"}}]}`+"\n\n"), nil
			})
			body, err := json.Marshal(recoveryRequestBody(protocol.path, true))
			if err != nil {
				t.Fatal(err)
			}
			server := newAPIHandler()
			serve := func() *httptest.ResponseRecorder {
				w := httptest.NewRecorder()
				server.ServeHTTP(w, httptest.NewRequest(http.MethodPost, protocol.path, strings.NewReader(string(body))))
				return w
			}
			maxSends, maxReplays := 1, 0
			if protocol.event == "" {
				maxSends, maxReplays = 2, 1
			}
			httpError := serve()
			if httpError.Code != http.StatusBadGateway || httpError.Header().Get("Content-Type") != "application/json" {
				t.Fatalf("HTTP error changed status or media type: %d %v", httpError.Code, httpError.Header())
			}
			failure := retryBudgetError(t, httpError.Body.String())
			if failure["error_code"] != "upstream_error" {
				t.Errorf("unexpected HTTP error: %v", failure)
			}
			assertSendBudget(t, failure, 1, maxSends, 0, maxReplays)

			stream := serve()
			if stream.Code != http.StatusOK || stream.Header().Get("Content-Type") != "text/event-stream" ||
				!strings.Contains(stream.Body.String(), "synthetic partial output") || !strings.Contains(stream.Body.String(), protocol.event) {
				t.Fatalf("unexpected terminal stream: %d %v %s", stream.Code, stream.Header(), stream.Body)
			}
			failure = retryBudgetError(t, stream.Body.String())
			if failure["error_code"] != "stream_closed_without_finish" || failure["retryable"] != false {
				t.Errorf("unexpected SSE error: %v", failure)
			}
			assertSendBudget(t, failure, 1, maxSends, 0, maxReplays)
			if sends != 2 {
				t.Errorf("upstream sends over two independent requests = %d, want 2", sends)
			}
		})
	}
}

func TestErrorContractSendBudgetOnCancellationAndValidation(t *testing.T) {
	withStreamTestAccount(t)
	ctx, cancel := context.WithCancel(context.Background())
	t.Cleanup(cancel)
	sends := 0
	useRetryBudgetTransport(t, 2, func(req *http.Request) (*http.Response, error) {
		sends++
		cancel()
		return nil, io.EOF
	})
	server := newAPIHandler()
	w := httptest.NewRecorder()
	server.ServeHTTP(w, httptest.NewRequest(http.MethodPost, "/v1/chat/completions", strings.NewReader("{")))
	if w.Code != http.StatusBadRequest {
		t.Fatalf("invalid JSON: status = %d, want 400", w.Code)
	}
	assertSendBudget(t, retryBudgetError(t, w.Body.String()), 0, 0, 0, 0)

	w = httptest.NewRecorder()
	server.ServeHTTP(w, streamTestRequest().WithContext(ctx))
	if w.Code != http.StatusBadGateway || sends != 1 {
		t.Fatalf("canceled before retry: sends = %d, response = %d %s", sends, w.Code, w.Body)
	}
	failure := retryBudgetError(t, w.Body.String())
	if failure["retryable"] != false {
		t.Errorf("canceled request marked retryable: %v", failure)
	}
	// retries = 2: 1 account × 2 dispatches + 2 per-dispatch network retries.
	assertSendBudget(t, failure, 1, 6, 0, 1)

	w = httptest.NewRecorder()
	server.ServeHTTP(w, streamTestRequest().WithContext(ctx))
	if sends != 1 {
		t.Fatalf("already-canceled request sent upstream: %d sends", sends)
	}
	assertSendBudget(t, retryBudgetError(t, w.Body.String()), 0, 6, 0, 1)
}

func TestErrorContractSendBudgetIncludesEmptyRecovery(t *testing.T) {
	setRecoveryTestConfig(t, true, "legacy")
	useRecoveryAccount(t)
	sends := 0
	useRetryBudgetTransport(t, 1, func(req *http.Request) (*http.Response, error) {
		sends++
		if sends == 1 {
			return nil, io.EOF
		}
		if sends == 2 {
			return retryBudgetResponse(http.StatusOK, budgetFixture(`{"reasoning_content":"synthetic reasoning"}`, "length")), nil
		}
		return nil, io.EOF
	})
	w := serveRecoveryTest(t, "/v1/chat/completions", false, nil)
	if sends != 3 || w.Code != http.StatusBadRequest {
		t.Fatalf("empty recovery: sends = %d, response = %d %s", sends, w.Code, w.Body)
	}
	failure := retryBudgetError(t, w.Body.String())
	if failure["code"] != "output_budget_exhausted" {
		t.Errorf("legacy output-budget code changed: %v", failure)
	}
	assertSendBudget(t, failure, 3, 3, 0, 0)
}

func TestErrorContractRetryBudgetSaturatingMul(t *testing.T) {
	for _, tc := range []struct{ a, b, want int }{
		{0, 2, 0}, {3, 2, 6}, {math.MaxInt / 2, 2, math.MaxInt - 1}, {math.MaxInt, 2, math.MaxInt},
	} {
		if got := saturatingMul(tc.a, tc.b); got != tc.want {
			t.Errorf("saturatingMul(%d, %d) = %d, want %d", tc.a, tc.b, got, tc.want)
		}
	}
}

func useRetryBudgetTransport(t *testing.T, retries int, roundTrip retryTransportFunc) {
	t.Helper()
	client, backoff := cfg.HttpClient, upstreamRetryBackoff
	upstreamConfigMu.Lock()
	oldRetries := upstreamTransientRetries
	upstreamTransientRetries = retries
	upstreamConfigMu.Unlock()
	upstreamRetryBackoff = time.Millisecond
	cfg.HttpClient = &http.Client{Transport: roundTrip}
	t.Cleanup(func() {
		cfg.HttpClient, upstreamRetryBackoff = client, backoff
		upstreamConfigMu.Lock()
		upstreamTransientRetries = oldRetries
		upstreamConfigMu.Unlock()
	})
}

func retryBudgetResponse(status int, body string) *http.Response {
	return &http.Response{StatusCode: status, Header: make(http.Header), Body: io.NopCloser(strings.NewReader(body))}
}

func retryBudgetError(t *testing.T, body string) map[string]any {
	t.Helper()
	payload := strings.TrimSpace(body)
	if i := strings.LastIndex(payload, "data: "); i >= 0 {
		payload = payload[i+len("data: "):]
	}
	var envelope struct {
		Error    map[string]any
		Response struct{ Error map[string]any }
	}
	if err := json.Unmarshal([]byte(payload), &envelope); err != nil {
		t.Fatalf("decode %q: %v", payload, err)
	}
	if envelope.Response.Error != nil {
		return envelope.Response.Error
	}
	if envelope.Error != nil {
		return envelope.Error
	}
	t.Fatalf("expected error in %q", payload)
	return nil
}

func assertSendBudget(t *testing.T, failure map[string]any, sends, maxSends, replays, maxReplays int) {
	t.Helper()
	budget, _ := failure["retry_budget"].(map[string]any)
	for key, want := range map[string]int{
		"upstream_attempts_used": sends, "upstream_attempts_max": maxSends,
		"stream_replays_used": replays, "stream_replays_max": maxReplays,
	} {
		if budget[key] != float64(want) {
			t.Errorf("retry_budget.%s = %v, want %d (budget = %v)", key, budget[key], want, budget)
		}
	}
}
