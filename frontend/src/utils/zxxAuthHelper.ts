/**
 * 国家中小学智慧教育平台本人登录凭据（ND_UC_AUTH）本地解析助手。
 * 仅做纯本地 JSON 解析提取 access_token 与 mac_key，不发起任何外部请求或绕过操作。
 */
export interface ParsedSmartEduAuth {
  accessToken: string;
  macKey: string;
}

export function parseSmartEduAuthJson(rawText: string): ParsedSmartEduAuth {
  const trimmed = (rawText || '').trim();
  if (!trimmed) {
    throw new Error('请先粘贴浏览器中本人的 ND_UC_AUTH 凭据 JSON 内容');
  }

  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    throw new Error('输入内容不是有效的 JSON，请确认已完整复制 localStorage 中对应键的值');
  }

  // 兼容外层带 { value: "{\"access_token\":..., \"mac_key\":...}" } 的嵌套结构
  if (parsed && typeof parsed === 'object' && 'value' in parsed) {
    const inner = (parsed as { value?: unknown }).value;
    if (typeof inner === 'string') {
      try {
        parsed = JSON.parse(inner);
      } catch {
        throw new Error('ND_UC_AUTH 中的 value 字段不是合法的 JSON 字符串');
      }
    } else if (inner && typeof inner === 'object') {
      parsed = inner;
    }
  }

  if (!parsed || typeof parsed !== 'object') {
    throw new Error('未在 JSON 中找到包含 access_token 与 mac_key 的对象');
  }

  const record = parsed as Record<string, unknown>;
  const accessToken = typeof record.access_token === 'string' ? record.access_token.trim() : '';
  const macKey = typeof record.mac_key === 'string' ? record.mac_key.trim() : '';

  if (!accessToken || !macKey) {
    throw new Error('缺少 access_token 或 mac_key 字段，请确认已登录本人智慧教育平台账号后再复制');
  }

  return { accessToken, macKey };
}
