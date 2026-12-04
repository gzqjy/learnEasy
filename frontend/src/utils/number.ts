/**
 * 将表单可选数字输入规范化为 number | null。
 * 仅当输入为空字符串、null、undefined 或非有限数字时返回 null，严格保留 0 与 0.0。
 */
export function normalizeOptionalNumber(
  value: number | string | null | undefined,
): number | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value === 'string') {
    const trimmed = value.trim();
    if (trimmed === '') {
      return null;
    }
    const numeric = Number(trimmed);
    return Number.isFinite(numeric) ? numeric : null;
  }
  return Number.isFinite(value) ? value : null;
}
