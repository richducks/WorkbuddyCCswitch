package main

// S1-04 统一错误契约：在保持 OpenAI（{"error":{"message","type","code"}}）与
// Anthropic（{"type":"error","error":{"type","message"}}）既有错误形状的前提下，
// 为所有错误出口统一附加可诊断字段。新字段一律放在 error 对象内部，旧客户端
// 忽略未知字段，向后兼容。
//
// 字段语义：
//
//	request_id    本次请求的网关 traceId，与日志/debugEvent 关联（无调试上下文时为空串）
//	error_code    网关内部错误分类（如 all_accounts_cooldown），不随协议翻译
//	stage         失败阶段，便于客户端区分问题出在哪一环
//	retryable     HTTP: 客户端侧重试是否可能成功（不承诺时效）；SSE: 已交付输出、
//	              请求已取消或错误不可重试时为 false
//	elapsed_ms    从请求进入到错误返回的耗时
//	retry_budget  本次请求已发起的模型发送次数和上限，另保留首字节前流重放次数和上限

import (
	"context"
	"encoding/json"
	"errors"
	"log"
	"net/http"
	"time"
)

// safeUpstreamSendError carries the original transient error when neither
// request headers nor body were written.
type safeUpstreamSendError struct{ cause error }

func (e *safeUpstreamSendError) Error() string { return e.cause.Error() }
func (e *safeUpstreamSendError) Unwrap() error { return e.cause }

type upstreamSendErrorKey struct{}

func withUpstreamSendError(r *http.Request, err error) *http.Request {
	var safe *safeUpstreamSendError
	return r.WithContext(context.WithValue(r.Context(), upstreamSendErrorKey{}, errors.As(err, &safe)))
}

func responseErrorRetryable(r *http.Request, code string, status int) bool {
	if r.Context().Err() != nil {
		return false
	}
	if code == "upstream_network_error" {
		safe, _ := r.Context().Value(upstreamSendErrorKey{}).(bool)
		return safe
	}
	return errorRetryable(code, status)
}

// errorStageFor 将内部错误分类映射到失败阶段。未识别的分类返回 unknown；
// 新增 errType 时应补充进映射，而不是依赖 unknown。
func errorStageFor(errType string) string {
	switch errType {
	case "method_not_allowed":
		return "routing"
	case "read_error":
		return "body_read"
	case "invalid_json", "invalid_request", "invalid_request_error":
		return "request_validation"
	case "model_disabled", "model_account_disabled":
		return "model_gate"
	case "no_auth", "invalid_api_key", "probe_local_only", "authentication_error":
		return "auth"
	case "no_account", "no_enabled_account", "no_available_account", "all_accounts_cooldown", "overloaded_error":
		return "account_selection"
	case "model_rate_limited", "rate_limit_error":
		return "upstream_rate_limit"
	case "model_requires_quota":
		return "upstream_quota"
	case "account_restricted", "permission_error":
		return "permission"
	case "concurrent_wait_canceled":
		return "concurrency"
	case "upstream_network_error", "upstream_error", "upstream_stream_interrupted", "upstream_stream_incomplete",
		"stream_interrupted", "stream_closed_without_finish", "stream_replay_failed", outputBudgetErrorCode:
		return "upstream"
	case "streaming_unsupported":
		return "stream_setup"
	case "aggregate_error":
		return "aggregate"
	case "translate_error":
		return "translate"
	case "encode_error":
		return "encode"
	case "internal_error", "api_error":
		return "internal"
	default:
		return "unknown"
	}
}

// errorRetryable 判定客户端重试是否可能成功。仅依据错误分类与状态码，不读取
// 账号状态；瞬时网络/限流/冷却/并发等待取消类为 true，请求体/鉴权/权限/额度类
// 为 false。未识别分类回落到状态码语义（502/503/429 可重试）。
func errorRetryable(errType string, statusCode int) bool {
	switch errType {
	case "upstream_network_error", "aggregate_error", "model_rate_limited", "rate_limit_error",
		"all_accounts_cooldown", "no_available_account", "no_enabled_account", "concurrent_wait_canceled":
		return true
	case "no_auth", "invalid_api_key", "authentication_error", "model_disabled", "model_account_disabled",
		"account_restricted", "permission_error", "probe_local_only", "model_requires_quota",
		"invalid_json", "invalid_request", "invalid_request_error", "read_error", "method_not_allowed":
		return false
	}
	return statusCode == http.StatusBadGateway || statusCode == http.StatusServiceUnavailable || statusCode == http.StatusTooManyRequests
}

// addStreamErrorMetadata 只扩展协议原有的 error 对象。
func addStreamErrorMetadata(r *http.Request, failure map[string]any, errorCode string, retryable bool, startTime time.Time) {
	failure["request_id"] = debugTraceID(r)
	failure["error_code"] = errorCode
	failure["stage"] = errorStageFor(errorCode)
	failure["retryable"] = retryable
	failure["elapsed_ms"] = time.Since(startTime).Milliseconds()
	failure["retry_budget"] = retryBudgetFor(r).snapshot()
}

// writeOpenAIErrorWithRequest 在 writeOpenAIError 的 OpenAI 形状上扩展契约字段。
// 保持 message/type/code 原义不变：type 为网关内部错误分类（与历史行为一致），
// code 为 HTTP 状态码。
func writeOpenAIErrorWithRequest(w http.ResponseWriter, r *http.Request, statusCode int, errType, message string) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(statusCode)
	_ = json.NewEncoder(w).Encode(map[string]any{
		"error": map[string]any{
			"message":      message,
			"type":         errType,
			"code":         statusCode,
			"request_id":   debugTraceID(r),
			"error_code":   errType,
			"stage":        errorStageFor(errType),
			"retryable":    responseErrorRetryable(r, errType, statusCode),
			"elapsed_ms":   time.Since(requestStartFor(r)).Milliseconds(),
			"retry_budget": retryBudgetFor(r).snapshot(),
		},
	})
}

// writeAnthropicErrorWithRequest 在 writeAnthropicError 的 Anthropic 形状上扩展契约字段。
// errType 为已按 Anthropic 协议翻译的公开类型；internalCode 为网关内部错误分类，
// 直接调用方无法区分时传空串，回落为 errType。
func writeAnthropicErrorWithRequest(w http.ResponseWriter, r *http.Request, statusCode int, errType, internalCode, message string) {
	if internalCode == "" {
		internalCode = errType
	}
	log.Printf("[请求失败] traceId=%s 协议=Anthropic 状态码=%d 错误类型=%s 结果=已返回错误，未作为成功响应 说明=错误详情仅返回调用方，日志不记录请求正文",
		debugTraceID(r), statusCode, internalCode)
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(statusCode)
	_ = json.NewEncoder(w).Encode(map[string]any{
		"type": "error",
		"error": map[string]any{
			"type":         errType,
			"message":      message,
			"request_id":   debugTraceID(r),
			"error_code":   internalCode,
			"stage":        errorStageFor(internalCode),
			"retryable":    responseErrorRetryable(r, internalCode, statusCode),
			"elapsed_ms":   time.Since(requestStartFor(r)).Milliseconds(),
			"retry_budget": retryBudgetFor(r).snapshot(),
		},
	})
}

// streamFailureRetryable 仅在首个有效输出前、请求未取消、且失败为瞬时网络读错误或
// 无 finish_reason 的干净 EOF 时建议客户端重试。已交付任何输出（含推理增量）的中断
// 不可重试：重试会让客户端收到重复内容。空闲读超时按非瞬时处理，不建议重试。
func streamFailureRetryable(r *http.Request, scanErr error, outputDelivered bool) bool {
	if r.Context().Err() != nil || outputDelivered {
		return false
	}
	if scanErr == nil {
		return true
	}
	return isTransientNetworkError(scanErr)
}
