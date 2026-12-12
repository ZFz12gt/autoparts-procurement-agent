---
name: web-content-fetcher
description: 把网页主体抽成 Markdown（去导航/广告，保留标题层级与表格），要引用正文时用
scope: procurement
version: 1
runtime:
  entry: fetcher.py
  interpreter: python
  timeout: 30
  network: true
  params:
    url:
      type: string
      required: true
---

# 网页转 Markdown

`run_skill("web-content-fetcher", {"url": "https://..."})`。

和 `web-scraper` 的区别：那个给结构化 JSON（要提数与链接），这个给**可引用的 Markdown**
（要贴进回答里）。两者都只用标准库。

## 输出
Markdown 文本：`# 标题` + 段落 + `| 表格 |` + 列表。超过 4000 字截断。

## 注意
- 仍然拒绝内网地址与云元数据段；
- 抽不到主体时返回空字符串并说明原因，不要拿标题冒充正文。
