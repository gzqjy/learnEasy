import { describe, expect, it } from 'vitest';
import { mount } from '@vue/test-utils';
import MarkdownMath from '@/components/MarkdownMath.vue';
import QrCodeCard from '@/components/QrCodeCard.vue';

describe('LearnEasy v2 核心组件', () => {
  it('MarkdownMath 安全渲染 LaTeX 公式并转义恶意脚本', () => {
    const wrapper = mount(MarkdownMath, {
      props: { content: '解方程 $2x + 3 = 11$，防注入 <script>alert(1)</script>' },
    });
    expect(wrapper.html()).toContain('katex');
    expect(wrapper.html()).not.toContain('<script>');
  });

  it('MarkdownMath 将含公式的 Markdown 表格渲染为规范 HTML 表格', () => {
    const md = [
      '根据下表数据：',
      '| 介质 | 声速 | 绝对值 |',
      '| :--- | :---: | ---: |',
      '| 空气 | $340\\,\\text{m/s}$ | $|x|=1$ |',
      '| 铁 | 5200 | $|-2|=2$ |',
    ].join('\n');
    const wrapper = mount(MarkdownMath, { props: { content: md } });
    expect(wrapper.find('table.md-table').exists()).toBe(true);
    expect(wrapper.findAll('table.md-table thead th').length).toBe(3);
    expect(wrapper.findAll('table.md-table tbody tr').length).toBe(2);
    expect(wrapper.html()).toContain('katex');
  });

  it('QrCodeCard 正确展示双模式答案二维码并派发模式切换事件', async () => {
    const wrapper = mount(QrCodeCard, {
      props: {
        editable: true,
        qr: {
          mode: 'both',
          mobile_url: 'http://192.168.1.10:8765/m/exam/demo',
          lan_qr_svg: '<svg id="lan"></svg>',
          offline_qr_svg: '<svg id="off"></svg>',
        },
      },
    });
    expect(wrapper.text()).toContain('手机扫码看高清解析');
    expect(wrapper.text()).toContain('纯离线简明答案码');
    const btns = wrapper.findAll('button');
    await btns[1].trigger('click');
    expect(wrapper.emitted('change-mode')?.[0]).toEqual(['offline_text']);
  });
});
