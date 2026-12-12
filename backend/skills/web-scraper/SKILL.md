---
name: web-scraper
description: 抓取网页并抽成结构化 JSON（标题/正文/表格/链接），需要看外部页面时用
scope: procurement
version: 1
runtime:
  entry: scraper.py
  interpreter: python
  timeout: 30
  network: true
  params:
    url:
      type: string
      required: true
    limit:
      type: integer
      default: 20
---

# 网页抓取

用 `run_skill("web-scraper", {"url": "https://..."})` 跑。脚本只用标准库
（`urllib` + `html.parser`），不装第三方包。

## 输出
JSON：`title`、`text`（正文纯文本，截断）、`tables`（每个表格的行）、`links`（前 N 条）。

## 注意
- 只抓 http/https；链接里的 `localhost`、内网段、云元数据地址会被拒绝；
- 抓不到内容（登录墙、反爬）时如实说「抓不到」，不要用搜索结果摘要假装是页面内容；
- 页面价格信息必须带抓取日期回答。
