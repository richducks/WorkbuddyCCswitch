// /api/* 响应的最小类型描述，字段取自 app/controller.py 的 status() 与 app/services/usage.py。
// S2-02（API 契约）落地后由 openapi 生成的类型替换本文件。

export type LivenessState = 'online' | 'offline' | 'unknown';

export type CheckinStatus = '' | 'success' | 'failed' | 'pending' | 'running' | 'missed' | (string & {});

export interface Quota {
  total: number | null;
  used: number | null;
  remaining: number | null;
  known: boolean | null;
  expireAt?: string | number | null;
  batches?: unknown[];
  reserve: number;
  trigger: number;
}

export interface Account {
  file: string;
  checkinOnly: boolean;
  autoCheckinEnabled: boolean;
  pinRank: number;
  seq: number;
  label: string;
  nickname: string | null;
  reserveBlocked: boolean;
  loaded: boolean;
  edition: string | null;
  state: string | null;
  schedulingEnabled: boolean | null;
  planLabel: string | null;
  quota: Quota | null;
  expireAt: number | null;
  expireIn: string | null;
  credentialExpireAt: number | null;
  checkin: {
    date: string | null;
    status: CheckinStatus;
    label: string;
    attempts: number | null;
    lastAt: number | null;
    nextAt: number | null;
    message: string;
  };
  growth: Record<string, unknown> | null;
  liveness: { state: LivenessState } | null;
  eligible: boolean;
  manualEligible: boolean;
}

export interface ExpiryWindow {
  quota: number;
  accounts: number;
}

export interface Summary {
  now: string;
  version: string;
  gatewayAlive: boolean;
  updatedAt: number | null;
  accounts: Account[];
  expiry?: { within3d?: ExpiryWindow; within7d?: ExpiryWindow; earliestAt?: number | null };
  // 字段由 controller.status() 总是给出，但类型标为可选：前端对缺失字段必须容错（E2E fixture 即不含）。
  credExpiry?: { count: number; earliestAt: number | null };
  autoCheckinEnabled: boolean;
  sessions: unknown[];
  hermes: Record<string, unknown>;
  modelCatalog: unknown;
  bridgePort: number;
  bridgeUrl: string;
  // 由 app/permissions.py 注入：当前角色的能力开关（如 usage_refresh）。
  permissions?: Record<string, boolean>;
}

export interface UsageKpi {
  requests: number;
  credit?: number | null;
  cost?: number | null;
  cache_rate?: number | null;
  codex_requests?: number | null;
  gateway_requests?: number | null;
  max_dt?: string | null;
  range?: string | null;
}

export interface UsagePayload {
  kpi: UsageKpi;
  generated: string;
}

export interface UsageSnapshotDoc {
  available: boolean;
  hint?: string;
  payload?: UsagePayload;
}

export interface UsageRefreshSummary {
  new_rows?: number;
  gateway_new_rows?: number;
  total_requests?: number;
}

export interface UsageRefreshResult {
  ok: boolean;
  error?: string;
  summary?: UsageRefreshSummary;
  snapshot?: UsageSnapshotDoc;
}

/** 通用写操作响应：后端各路由字段不一，统一按 ok/error 归一，其余字段容错透传。 */
export interface ActionResult {
  ok?: boolean;
  error?: string;
  message?: string;
  [key: string]: unknown;
}

/** 供应商：只描述可安全展示的字段，密钥类字段禁止进入前端状态。 */
export interface Provider {
  id?: string | number;
  name?: string;
  type?: string;
  status?: string;
  model?: string;
  baseUrl?: string;
  enabled?: boolean;
  [key: string]: unknown;
}

export interface ProvidersPayload {
  providers?: Provider[];
  items?: Provider[];
  [key: string]: unknown;
}

/** 会话条目：字段随后端版本演进，保留索引签名容错。 */
export interface SessionInfo {
  id?: string | number;
  sid?: string;
  label?: string;
  state?: string;
  createdAt?: number | string | null;
  [key: string]: unknown;
}

export interface SessionsPayload {
  sessions?: SessionInfo[];
  items?: SessionInfo[];
  [key: string]: unknown;
}

/** 诊断快照：所有敏感字段只以布尔/字段名出现，不回显值。 */
export interface DiagnosticsSnapshot {
  gatewayAlive?: boolean;
  bridgePort?: number;
  bridgeUrl?: string;
  version?: string;
  media?: Record<string, unknown>;
  hermes?: Record<string, unknown>;
  [key: string]: unknown;
}
