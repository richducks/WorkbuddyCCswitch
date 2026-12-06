// 写操作统一封装：所有请求经 apiPost（同源 Cookie + CSRF 由 client 层注入），
// 业务错误由 ApiError 抛出，页面层只负责转成 n-alert。禁止新增绕过 dispatch_console_api 的直连接口。
import { apiGet, apiPost } from './client';
import type { ActionResult, DiagnosticsSnapshot, ProvidersPayload, SessionsPayload } from './types';

export function listProviders() {
  return apiGet<ProvidersPayload>('/api/providers');
}

export function addProvider(body: Record<string, unknown>) {
  return apiPost<ActionResult>('/api/providers/add', body);
}

export function editProvider(body: Record<string, unknown>) {
  return apiPost<ActionResult>('/api/providers/edit', body);
}

export function removeProvider(body: Record<string, unknown>) {
  return apiPost<ActionResult>('/api/providers/remove', body);
}

export function listSessions() {
  return apiGet<SessionsPayload>('/api/session');
}

export function cancelSession(body: Record<string, unknown>) {
  return apiPost<ActionResult>('/api/session/cancel', body);
}

export function getDiagnostics() {
  return apiGet<DiagnosticsSnapshot>('/api/media/status');
}

export function getHermesConfig() {
  return apiGet<Record<string, unknown>>('/api/hermes/key');
}

export function addAccount(body: Record<string, unknown>) {
  return apiPost<ActionResult>('/api/accounts', body);
}

export function moveAccount(body: Record<string, unknown>) {
  return apiPost<ActionResult>('/api/accounts/move', body);
}

export function promoteAccount(body: Record<string, unknown>) {
  return apiPost<ActionResult>('/api/accounts/promote', body);
}

export function removeAccount(body: Record<string, unknown>) {
  return apiPost<ActionResult>('/api/accounts/remove', body);
}

export function setLabels(body: Record<string, unknown>) {
  return apiPost<ActionResult>('/api/labels', body);
}

export function setReserve(body: Record<string, unknown>) {
  return apiPost<ActionResult>('/api/reserve', body);
}

export function setReserveAll(body: Record<string, unknown>) {
  return apiPost<ActionResult>('/api/reserve/all', body);
}

export function setPins(body: Record<string, unknown>) {
  return apiPost<ActionResult>('/api/pins', body);
}

export function setOrder(body: Record<string, unknown>) {
  return apiPost<ActionResult>('/api/order', body);
}

export function manualCheckin(body: Record<string, unknown>) {
  return apiPost<ActionResult>('/api/checkin/manual', body);
}

export function checkinAll(body: Record<string, unknown>) {
  return apiPost<ActionResult>('/api/checkin/all', body);
}

export function saveCheckinSettings(body: Record<string, unknown>) {
  return apiPost<ActionResult>('/api/checkin/settings', body);
}

/** 后端对部分路由返回 ok=false 而非 HTTP 错误，这里统一转成异常，避免页面重复判断。 */
export function assertOk(result: ActionResult, fallback: string): void {
  if (result.ok === false) throw new Error(result.error || fallback);
}
