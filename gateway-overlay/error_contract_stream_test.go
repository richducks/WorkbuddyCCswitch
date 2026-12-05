package main

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestTerminalStreamErrorContract(t *testing.T) {
	withStreamTestAccount(t)

	type streamer func(http.ResponseWriter, *http.Request, *http.Response, string, uint64, *Account, *upstreamProfile, time.Time)
	protocols := []struct {
		name, path, event, interruptedType, eofType, usageField string
		stream                                                  streamer
	}{
		{"chat", "/v1/chat/completions", "", "upstream_stream_interrupted", "upstream_stream_incomplete", "completion_tokens", streamChatResponse},
		{"messages", "/v1/messages", "error", "api_error", "api_error", "output_tokens",
			func(w http.ResponseWriter, r *http.Request, resp *http.Response, model string, id uint64, acc *Account, profile *upstreamProfile, started time.Time) {
				streamMessagesResponse(w, r, resp, model, id, acc, profile, started, false)
			}},
		{"responses", "/v1/responses", "response.failed", "", "", "", streamResponsesResponse},
	}

	const partialText = "synthetic partial output"
	const partialSSE = "data: " + `{"choices":[{"index":0,"delta":{"content":"synthetic partial output"}}]}` + "\n\n"
	const toolName = "synthetic_tool"
	const toolSSE = "data: " + `{"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"call_fixture","type":"function","function":{"name":"synthetic_tool","arguments":"{"}}]}}]}` + "\n\n"
	const commentSSE = ": synthetic keepalive\n\n"
	const successfulSSE = "data: " + `{"choices":[{"index":0,"delta":{"content":"unexpected success"},"finish_reason":"stop"}]}` + "\n\ndata: [DONE]\n\n"
	const credential = "synthetic preserved credential"
	const traceID = "synthetic-terminal-stream-error"
	const model = "deepseek-v4.1-flash"
	reset := errors.New("read: connection reset by peer")

	for _, protocol := range protocols {
		t.Run(protocol.name, func(t *testing.T) {
			eofMessage := "上游流正常结束，但没有 finish_reason，不能当成完整回复"
			if protocol.name == "messages" {
				eofMessage = "上游流结束但没有 finish_reason，本次回复不完整"
			}
			interruptMessage := "上游流式响应中断，本次回复不完整"
			type streamCase struct {
				name, data, code, stage, legacyType, message string
				readErr                                      error
				outputMarker                                 string
				retryable, canceled                          bool
			}
			cases := []streamCase{
				{
					name: "typed_upstream_error",
					data: "data: " + `{"error":{"code":6004,"message":"synthetic provider error"}}` + "\n\n" + successfulSSE,
					code: "upstream_error", stage: "upstream", legacyType: "api_error",
					message: "上游错误（业务码 6004）：synthetic provider error",
				},
				{
					name: "account_restriction",
					data: "data: " + `{"error":{"code":11140,"message":"账号存在异常行为，已被限制使用"}}` + "\n\n" + successfulSSE,
					code: "account_restricted", stage: "permission", legacyType: "permission_error",
					message: "上游确认账号风控限制，本次请求已停止换号",
				},
				{
					name: "eof_before_output", data: commentSSE, retryable: true,
					code: "stream_closed_without_finish", stage: "upstream", legacyType: protocol.eofType, message: eofMessage,
				},
				{
					name: "eof_after_output", data: partialSSE, outputMarker: partialText,
					code: "stream_closed_without_finish", stage: "upstream", legacyType: protocol.eofType, message: eofMessage,
				},
				{
					name: "eof_after_tool_delta", data: toolSSE, outputMarker: toolName,
					code: "stream_closed_without_finish", stage: "upstream", legacyType: protocol.eofType, message: eofMessage,
				},
				{
					name: "network_interruption_before_output", data: commentSSE, readErr: reset, retryable: true,
					code: "stream_interrupted", stage: "upstream", legacyType: protocol.interruptedType, message: interruptMessage,
				},
				{
					name: "network_interruption_after_output", data: partialSSE, readErr: reset, outputMarker: partialText,
					code: "stream_interrupted", stage: "upstream", legacyType: protocol.interruptedType, message: interruptMessage,
				},
				{
					name: "permanent_interruption", data: commentSSE, readErr: errors.New("invalid upstream framing"),
					code: "stream_interrupted", stage: "upstream", legacyType: protocol.interruptedType, message: interruptMessage,
				},
				{
					name: "canceled_client", data: commentSSE, readErr: reset, canceled: true,
					code: "stream_interrupted", stage: "upstream", legacyType: protocol.interruptedType, message: interruptMessage,
				},
			}
			if protocol.usageField != "" {
				cases = append(cases, streamCase{
					name: "output_budget_exhausted", data: budgetFixture(`{}`, "length"),
					code: "output_budget_exhausted", stage: "upstream", legacyType: "invalid_request_error",
					message: "上游已耗尽本次输出预算，但未生成正文或工具调用。请调整思考档位或输出预算后再试；网关不会因此自动重试，也不会更改模型或思考设置。",
				})
			}

			for _, tc := range cases {
				t.Run(tc.name, func(t *testing.T) {
					acc := &Account{Path: filepath.Join(t.TempDir(), "synthetic.json"), Edition: "cn"}
					if tc.code == "account_restricted" {
						if err := os.WriteFile(acc.Path, []byte(credential), 0600); err != nil {
							t.Fatal(err)
						}
					}

					req := httptest.NewRequest(http.MethodPost, protocol.path, nil)
					if tc.canceled {
						ctx, cancel := context.WithCancel(req.Context())
						cancel()
						req = req.WithContext(ctx)
					}
					started := time.Now().Add(-250 * time.Millisecond)
					ensureDebugRequestContext(req, traceID, started)
					var reader io.Reader = strings.NewReader(tc.data)
					if tc.readErr != nil {
						reader = &dataThenErrorReader{data: []byte(tc.data), err: tc.readErr}
					}
					upstream := &http.Response{StatusCode: http.StatusOK, Body: io.NopCloser(reader)}
					w := httptest.NewRecorder()
					protocol.stream(w, req, upstream, model, 1, acc, profileForEdition("cn"), started)

					if w.Code != http.StatusOK || w.Header().Get("Content-Type") != "text/event-stream" {
						t.Fatalf("expected SSE response, got HTTP %d %q", w.Code, w.Header().Get("Content-Type"))
					}
					output := w.Body.String()
					for _, marker := range []string{"data: [DONE]", "event: message_stop", "event: response.completed", "unexpected success", credential} {
						if strings.Contains(output, marker) {
							t.Errorf("unexpected %q in failed stream: %s", marker, output)
						}
					}
					if tc.outputMarker != "" && !strings.Contains(output, tc.outputMarker) {
						t.Errorf("missing partial output %q: %s", tc.outputMarker, output)
					}
					frames := strings.Split(strings.TrimSpace(output), "\n\n")
					frame := frames[len(frames)-1]
					prefix := "data: "
					if protocol.event != "" {
						prefix = "event: " + protocol.event + "\n" + prefix
					}
					payload, ok := strings.CutPrefix(frame, prefix)
					if !ok {
						t.Fatalf("terminal frame=%q, want prefix %q", frame, prefix)
					}
					var envelope map[string]any
					if err := json.Unmarshal([]byte(payload), &envelope); err != nil {
						t.Fatalf("decode terminal frame: %v", err)
					}
					if protocol.event != "" && envelope["type"] != protocol.event {
						t.Errorf("terminal type=%v, want %q", envelope["type"], protocol.event)
					}
					errorContainer := envelope
					if protocol.name == "responses" {
						errorContainer, ok = envelope["response"].(map[string]any)
						if !ok || errorContainer["status"] != "failed" {
							t.Fatalf("expected failed response object: %v", envelope)
						}
					}
					terminal, ok := errorContainer["error"].(map[string]any)
					if !ok {
						t.Fatalf("missing nested terminal error: %v", envelope)
					}
					if tc.legacyType != "" && terminal["type"] != tc.legacyType {
						t.Errorf("error.type=%v, want %q", terminal["type"], tc.legacyType)
					}
					legacyMessagesError := protocol.name == "messages" && (tc.code == "stream_interrupted" || tc.code == "stream_closed_without_finish")
					if !legacyMessagesError && terminal["code"] != tc.code {
						t.Errorf("error.code=%v, want %q", terminal["code"], tc.code)
					}
					for key, want := range map[string]any{
						"message": tc.message, "error_code": tc.code, "stage": tc.stage,
						"request_id": traceID, "retryable": tc.retryable,
					} {
						if terminal[key] != want {
							t.Errorf("error.%s=%v, want %v", key, terminal[key], want)
						}
					}
					elapsed, ok := terminal["elapsed_ms"].(float64)
					if !ok || elapsed < 250 {
						t.Errorf("error.elapsed_ms=%v, want numeric duration from request start", terminal["elapsed_ms"])
					}
					budget, ok := terminal["retry_budget"].(map[string]any)
					if !ok || budget["stream_replays_used"] != float64(0) || budget["stream_replays_max"] != float64(0) {
						t.Errorf("error.retry_budget=%v, want zero stream replays used and available", terminal["retry_budget"])
					}

					if tc.code == "output_budget_exhausted" {
						usage, _ := envelope["usage"].(map[string]any)
						if usage[protocol.usageField] != float64(128000) {
							t.Errorf("terminal usage=%v, want %s=128000", usage, protocol.usageField)
						}
					}
					if tc.code == "account_restricted" {
						if !acc.Disabled {
							t.Error("restriction did not disable the synthetic account")
						}
						if _, err := os.Stat(acc.Path + ".disabled"); err != nil {
							t.Errorf("restriction marker was not persisted: %v", err)
						}
						saved, err := os.ReadFile(acc.Path)
						if err != nil || string(saved) != credential {
							t.Errorf("restriction did not preserve the synthetic credential: %v", err)
						}
					}
				})
			}
		})
	}
}
