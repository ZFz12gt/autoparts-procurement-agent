import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import Markdown from "./Markdown";

/**
 * 回答的可读性靠这层渲染：采购对比答出来的就是表格，纯文本渲染等于把 `|`
 * 原样丢给用户。所以测的是「这些块级元素真的被解析了」，不是样式。
 */

function render(text: string): string {
  return renderToStaticMarkup(<Markdown text={text} />);
}

describe("Markdown 渲染", () => {
  it("GFM 表格渲染成 table", () => {
    const html = render("| 零件 | 单价 |\n| --- | --- |\n| 机油滤清器 | 45.00 |");

    expect(html).toContain("<table>");
    expect(html).toContain("<th>零件</th>");
    expect(html).toContain("<td>45.00</td>");
  });

  it("列表与加粗不被当字面量", () => {
    const html = render("- 曼牌\n- **博世**");

    expect(html).toContain("<li>曼牌</li>");
    expect(html).toContain("<strong>博世</strong>");
  });

  it("链接新窗口打开（单页应用里普通跳转会丢掉整段对话）", () => {
    const html = render("[供应商门户](https://example.com)");

    expect(html).toContain('target="_blank"');
    expect(html).toContain('rel="noreferrer"');
  });

  it("原始 HTML 不执行：模型输出是不可信内容", () => {
    const html = render('<script>alert("x")</script>');

    expect(html).not.toContain("<script>");
    expect(html).not.toContain("alert(\"x\")");
  });

  it("空文本渲染成空内容而不是报错", () => {
    expect(render("")).not.toContain("<p>");
  });
});
