// 同源 API 客户端：Cookie 会话 + CSRF 请求头，约定与旧控制台 index.html 的 api()/post() 完全一致，
// 后端（app/permissions.py）无需为 /v2/ 新增任何 JSON 端点。

export class ApiError extends Error {
  readonly status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

// 会话失效后交回服务端登录页，登录成功由 Flask 按 next 回到 /v2/。
export const LOGIN_URL = '/login/?next=/v2/';

function metaCsrf(): string {
  return document.querySelector('meta[name="wb-csrf"]')?.getAttribute('content') ?? '';
}

async function request<T>(path: string, init: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, { credentials: 'same-origin', cache: 'no-store', ...init });
  } catch (err) {
    throw new ApiError(0, `网络错误：无法连接控制台（${err instanceof Error ? err.message : String(err)}）`);
  }
  if (response.status === 401) {
    window.location.assign(LOGIN_URL);
    throw new ApiError(401, '会话已失效，正在跳转登录页…');
  }
  const text = await response.text();
  let data: unknown = null;
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      // 非 JSON 响应（如 CSRF 校验失败的纯文本页），按状态码归一为错误信息。
    }
  }
  if (!response.ok) {
    const detail = data && typeof data === 'object' && 'error' in data ? String((data as { error: unknown }).error) : '';
    throw new ApiError(response.status, detail || `HTTP ${response.status}`);
  }
  return data as T;
}

export function apiGet<T>(path: string): Promise<T> {
  return request<T>(path, { method: 'GET' });
}

export function apiPost<T>(path: string, body: unknown = {}): Promise<T> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  const csrf = metaCsrf();
  if (csrf) headers['X-CSRFToken'] = csrf;
  return request<T>(path, { method: 'POST', headers, body: JSON.stringify(body) });
}
