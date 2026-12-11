# Skills：渐进披露

## 问题

「采购统计口径」「供应商准入步骤」这类手册动辄几千字。全塞进系统提示，每轮都要为它们付
token，而 90% 的提问用不到。

## 做法：四步，按需展开

| 步 | 模型看到什么 | 工具 |
|---|---|---|
| 1 | 系统提示里只有**索引**：名字 + 一句话 | （自动注入） |
| 2 | 需要时读正文 | `read_skill(name)` |
| 3 | 多文件技能再读资源（模板、样例、脚本） | `read_skill_resource(name, path)` |
| 4 | 声明了 `runtime` 的技能在沙箱里跑 | `run_skill(name, params)` |

索引里**不放正文**，这一步是整套设计的意义所在：正文只在这一轮出现，下一轮不再占预算。

## 两种布局

```
skills/
├── procurement-analysis.md      # 单文件：只有正文
├── price-comparison.md
├── supplier-analysis.md
├── supplier-price-urls.md
├── report-generator.md
├── inventory-optimizer.md
├── inventory-replenish.md
├── supplier-onboarding.md
├── web-scraper/                 # 目录布局：带资源与 runtime
│   ├── SKILL.md
│   └── scraper.py
└── web-content-fetcher/
    ├── SKILL.md
    └── fetcher.py
```

目录布局的 front-matter 可以声明运行方式：

```yaml
---
name: web-scraper
description: 把一批数据导出成规范报表
runtime:
  entry: scraper.py
  interpreter: python
  timeout: 30
  network: true          # 只有声明了才会拿到网络，默认 none
  params:
    url: {required: true}
---
```

## 安全边界

| 风险 | 处理 |
|---|---|
| 目录穿越 | 技能名必须匹配 `^[a-z0-9][a-z0-9_-]{0,63}$`；资源名必须命中白名单 |
| 任意命令执行 | `run_skill` 只跑技能声明的 `entry`，模型只能填**参数值**，改不了解释器与入口 |
| 无沙箱时执行 | 不开 `SANDBOX_ENABLED` 就**不注册** `run_skill`——宿主上跑脚本等于把 shell 交给模型 |
| 脚本路径穿越 | `runtime.entry` 必须解析到技能目录内（`../x.py` 会被拒） |
| 联网 | 默认 `--network none`；只有技能声明 `runtime.network: true` 才用 bridge，模型改不了 |
| 容器里没有脚本文件 | 脚本**内容**从 stdin 喂给容器里的 `python -`（不往容器里写代码，少一条同步故障） |
| 脚本偷改技能 | 技能目录以 `:ro` 只读挂到容器 `/skill`，脚本能 `open('/skill/data.csv')` 读数据，写不回去 |
| 复用的容器拿不到挂载 | 预热池明确拒绝 `mount`（容器不重启，挂不进去）：要读资源就一次性容器 |
| 坏文件拖垮启动 | 单份技能解析失败只跳过它并记 ERROR，进程照常起 |

## 自检

```bash
cd backend && uv run pytest tests/unit/agent/test_skills.py -q
```

覆盖：仓库自带技能可解析、名字非法/缺 description/正文为空会被跳过、索引里没有正文、
资源越界被拒、`run_skill` 参数校验与命令拼装。
