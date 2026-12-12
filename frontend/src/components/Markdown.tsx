"use client";

/**
 * 模型回答的渲染。回答里几乎一定有列表、表格和加粗——按纯文本渲染出来就是一堆
 * `|` 和 `**`，读的人得自己在脑子里排版。
 *
 * 开着 GFM（表格、删除线、任务列表）而不是只开 CommonMark：采购对比答出来就是表格，
 * 这是本项目最常见的输出形状。
 *
 * 链接一律新窗口打开：这是单页应用，普通跳转会连整段对话一起丢掉。
 */

import type { ComponentPropsWithoutRef } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

/** react-markdown 会给组件塞一个 `node`，直接铺到 DOM 上会变成非法属性。 */
function ExternalLink({ node: _node, ...props }: ComponentPropsWithoutRef<"a"> & { node?: unknown }) {
  return <a {...props} target="_blank" rel="noreferrer" />;
}

/**
 * 表格包一层可滚容器。直接给 <table> 写 `overflow-x` 需要配 `display:block`，
 * 而那会把表格布局降成块布局：列宽塌到单字宽，短字段变成竖排。
 */
function ScrollableTable({
  node: _node,
  ...props
}: ComponentPropsWithoutRef<"table"> & { node?: unknown }) {
  return (
    <div className="table-wrap">
      <table {...props} />
    </div>
  );
}

export default function Markdown({ text }: { text: string }) {
  return (
    <div className="md">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{ a: ExternalLink, table: ScrollableTable }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}
