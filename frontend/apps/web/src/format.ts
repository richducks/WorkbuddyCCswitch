// 展示格式化：与旧控制台 index.html 的 fmtQuota/fmtTime/fmtExpire 口径一致，保证两套入口数字对得上。

export function fmtQuota(value: number | null | undefined): string {
  const n = Number(value);
  if (value == null || !Number.isFinite(n)) return '—';
  return n.toLocaleString('zh-CN', { maximumFractionDigits: 2 });
}

function toDate(value: number): Date {
  // 兼容秒 / 毫秒时间戳
  return new Date(value < 1e12 ? value * 1000 : value);
}

export function fmtTime(value: number | null | undefined): string {
  if (!value) return '—';
  return toDate(value).toLocaleString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' });
}

export function fmtClock(value: number | null | undefined): string {
  if (!value) return '—';
  return toDate(value).toLocaleTimeString('zh-CN', { hour12: false, timeZone: 'Asia/Shanghai' });
}

export type ExpireLevel = '' | 'warn' | 'bad';

export interface ExpireText {
  text: string;
  level: ExpireLevel;
}

export function fmtExpire(value: number | null | undefined): ExpireText | null {
  const n = Number(value);
  // 0 = 未知（无带截止时间的权益）
  if (!value || !Number.isFinite(n) || n <= 0) return null;
  const d = toDate(n);
  const text = new Intl.DateTimeFormat('zh-CN', {
    timeZone: 'Asia/Shanghai',
    hour12: false,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
  }).format(d);
  const left = d.getTime() - Date.now();
  return { text, level: left <= 0 ? 'bad' : left <= 3 * 86_400_000 ? 'warn' : '' };
}

/** 距离到期还剩几天（向上取整），非未来时间返回 0。 */
export function daysLeft(value: number | null | undefined): number {
  const n = Number(value);
  if (!value || !Number.isFinite(n) || n <= 0) return 0;
  return Math.max(0, Math.ceil((toDate(n).getTime() - Date.now()) / 86_400_000));
}

export function fmtInt(value: number | null | undefined): string {
  return value == null ? '—' : value.toLocaleString('en-US');
}

export function fmtMoney(value: number | null | undefined): string {
  if (value == null) return '—';
  const v = Number(value);
  return '$' + v.toFixed(v > 0 && v < 0.01 ? 4 : 2);
}

export function fmtCredit(value: number | null | undefined): string {
  return value == null ? '—' : `${fmtInt(value)} 点`;
}
