import { describe, expect, it } from 'vitest';
import { mount, flushPromises } from '@vue/test-utils';
import MarkdownLatexView from '../components/MarkdownLatexView.vue';
import MermaidDiagram from '../components/MermaidDiagram.vue';

describe('MarkdownLatexView 组件测试', () => {
  it('应使用本地 KaTeX 渲染行内与块级公式，产出 .katex 节点', () => {
    const content = [
      '已知函数表达式为 $x^2 + 1$，并且分数形式为：',
      '',
      '$$\\frac{a}{b}$$',
      '',
      '以及括号定界符 \\(2x - 3\\) 与块级定界符 \\[y = kx + b\\]。',
    ].join('\n');

    const wrapper = mount(MarkdownLatexView, {
      props: { content },
    });

    const katexNodes = wrapper.findAll('.katex');
    expect(katexNodes.length).toBeGreaterThanOrEqual(4);
    expect(wrapper.findAll('.katex-display').length).toBeGreaterThanOrEqual(2);
  });

  it('应对普通文本中的 XSS 载荷严格转义，严禁注入可执行脚本或事件属性', () => {
    const malicious = [
      '题目正文 <script>alert(1)</script> 测试内容。',
      '恶意图片 <img src="x" onerror="alert(1)" /> 与 <a href="javascript:alert(2)">点击</a>。',
      '危险 Markdown 链接 [点我](javascript:alert(3)) 。',
    ].join('\n');

    const wrapper = mount(MarkdownLatexView, {
      props: { content: malicious },
    });

    expect(wrapper.find('script').exists()).toBe(false);
    expect(wrapper.find('a').exists()).toBe(false);
    const allImgs = wrapper.findAll('img');
    for (const img of allImgs) {
      expect(img.attributes('onerror')).toBeUndefined();
    }
    const html = wrapper.html();
    expect(html).not.toContain('<script>');
    expect(html).not.toContain('<img');
    expect(html).not.toContain('<a ');
    expect(wrapper.text()).toContain('<script>alert(1)</script>');
  });

  it('应安全清洗内联 SVG 并剥离潜在危险元素或属性', () => {
    const svgWithXss = [
      '示意图如下：',
      '<svg viewBox="0 0 100 100" onload="alert(1)"><script>alert(2)</script><circle cx="50" cy="50" r="30" /></svg>',
    ].join('\n');

    const wrapper = mount(MarkdownLatexView, {
      props: { content: svgWithXss },
    });

    expect(wrapper.find('script').exists()).toBe(false);
    const svg = wrapper.find('svg');
    expect(svg.exists()).toBe(true);
    expect(svg.attributes('onload')).toBeUndefined();
    expect(svg.find('circle').exists()).toBe(true);
  });

  it('应彻底移除 <use> 标签，并拦截含控制字符 java\\tscript: 与外部引用的 href/xlink:href', () => {
    const maliciousSvg = [
      '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 120 80">',
      '<use xlink:href="https://evil.test/x.svg#a" />',
      `<path d="M0 0 L10 10" xlink:href="java\tscript:alert(1)" href="https://evil.test/leak" />`,
      '<path d="M5 5 L20 20" href="#arrow_head" />',
      '<circle cx="40" cy="40" r="12" />',
      '</svg>',
    ].join('');

    const wrapper = mount(MarkdownLatexView, {
      props: { content: maliciousSvg },
    });

    const svg = wrapper.find('svg');
    expect(svg.exists()).toBe(true);
    expect(svg.find('use').exists()).toBe(false);
    expect(svg.find('circle').exists()).toBe(true);

    const paths = svg.findAll('path');
    expect(paths.length).toBe(2);
    expect(paths[0].attributes('xlink:href')).toBeUndefined();
    expect(paths[0].attributes('href')).toBeUndefined();
    expect(paths[1].attributes('href')).toBe('#arrow_head');

    const html = wrapper.html();
    expect(html).not.toContain('<use');
    expect(html).not.toContain('evil.test');
    expect(html).not.toMatch(/javascript:/i);
  });
});

describe('MermaidDiagram 组件测试', () => {
  it('遇到非法 Mermaid 源码时必须优雅降级显示告警与源码兜底框，不抛未捕获异常', async () => {
    const invalidSource = 'not_a_valid_diagram ??? {{{ --> ===';

    const wrapper = mount(MermaidDiagram, {
      props: {
        code: invalidSource,
        title: '测试异常导图',
      },
    });

    await flushPromises();
    await new Promise((resolve) => setTimeout(resolve, 30));
    await flushPromises();

    expect(wrapper.find('[data-testid="mermaid-fallback"]').exists()).toBe(true);
    expect(wrapper.text()).toContain('降级');
    expect(wrapper.find('pre').text()).toContain(invalidSource);
  });
});
