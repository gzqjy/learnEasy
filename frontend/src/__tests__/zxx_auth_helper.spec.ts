import { describe, expect, it } from 'vitest';
import { parseSmartEduAuthJson } from '@/utils/zxxAuthHelper';

describe('parseSmartEduAuthJson', () => {
  it('能解析 localStorage 嵌套 value 字符串中的 access_token 与 mac_key', () => {
    const raw = JSON.stringify({
      value: JSON.stringify({
        access_token: 'AT_SAMPLE_12345',
        mac_key: 'MK_SAMPLE_67890',
        expires_at: '2026-12-31T00:00:00Z',
      }),
      expire: 1799999999999,
    });
    const parsed = parseSmartEduAuthJson(raw);
    expect(parsed.accessToken).toBe('AT_SAMPLE_12345');
    expect(parsed.macKey).toBe('MK_SAMPLE_67890');
  });

  it('能解析扁平对象中的 access_token 与 mac_key', () => {
    const raw = JSON.stringify({
      access_token: '  AT_FLAT_1  ',
      mac_key: '  MK_FLAT_2  ',
    });
    const parsed = parseSmartEduAuthJson(raw);
    expect(parsed).toEqual({ accessToken: 'AT_FLAT_1', macKey: 'MK_FLAT_2' });
  });

  it('非法 JSON 或缺失关键字段时抛出清晰中文报错', () => {
    expect(() => parseSmartEduAuthJson('')).toThrow(/粘贴/);
    expect(() => parseSmartEduAuthJson('{not-json')).toThrow(/有效.*JSON/);
    expect(() => parseSmartEduAuthJson(JSON.stringify({ access_token: 'only-token' }))).toThrow(/mac_key/);
  });
});
