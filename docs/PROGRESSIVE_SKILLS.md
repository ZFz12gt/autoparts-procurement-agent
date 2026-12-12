# Skills：渐进披露

## 问题

「采购统计口径」「供应商准入步骤」这类手册动辄几千字。全塞进系统提示，每轮都要为它们付
token，而 90% 的提问用不到。

## 做法：四步，按需展开

| 步 | 模型看到什么 | 工具 |
|---|---|---|
| 1 | 系统提示里只有**索引**：名字 + 一句话 | （`SkillCatalogMiddleware` 每轮填充） |
| 2 | 需要时读正文 | `read_skill(skill_id)`（`builtin/<名字>`，裸名字也认） |
| 3 | 多文件技能再读资源（模板、样例、脚本） | `read_skill_resource(skill_id, path, offset, max_chars)` |
| 4 | 声明了 `runtime` 的技能在沙箱里跑 | `run_skill(skill_id, params)` |

索引里**不放正文**，这一步是整套设计的意义所在：正文只在这一轮出现，下一轮不再占预算。

索引不是启动时拼死的字符串。系统提示里只留一个槽位 `<!-- SKILLS_CATALOG -->`，
`SkillCatalogMiddleware` 在每次模型调用前用当前的技能表填它；工具目录走同一个
`SkillLibrary`，所以**改完技能文件下一轮就生效**，不用重启进程，也不会出现
「索引里有、`read_skill` 却说不存在」。索引本身不写进对话历史，否则会随轮数累加。

技能多了以后，索引也不是“一次全看”：`list_skills(query, offset, limit)` 按关键词分页，
返回 `total` 与 `next_offset`，没看完就接着翻。`read_skill_resource` 同理——
默认一次读完（12000 字符），超长资源按 `offset` 分片，`next_offset` 为空才算读完。

读取类工具统一返回 `skill_id` / `content` / `complete` / `sha256` / `execution_path`：
`sha256` 供前端做缓存与去重，`execution_path` 是 `run_skill` 里脚本的真实位置
（技能目录只读挂到沙箱 `/skill`，不返回宿主路径）。

索引总量封顶 8000 字，超出时末尾会提示「目录显示 x/y 项，其余用 `list_skills` 搜索翻页」。

## 布局：任意深度

```
skills/
├── procurement-analysis.md        # 单文件：只有正文
├── price-comparison.md
├── supplier-onboarding.md
├── web-scraper/                   # 目录布局：带资源与 runtime
│   ├── SKILL.md
│   ├── scraper.py
│   └── templates/                 # 资源可以放在子目录里
│       └── quote.csv
└── web-content-fetcher/
    ├── SKILL.md
    └── fetcher.py
```

按品类分子目录（`procurement/web-scraper/SKILL.md`）同样能被加载：扫描是 `rglob`，
只认一层等于把一个目录结构问题变成代码问题。规则只有两条：

- 和 `SKILL.md` 同目录的 markdown 是**资源**，不是技能（一个目录不会变成两个条目）；
- 隐藏目录/隐藏文件不扫（里面放的多半是缓存或凭证）。

目录布局的 front-matter 可以声明运行方式：

```yaml
---
name: web-scraper
description: 抓取网页并抽成结构化 JSON
runtime:
  entry: scraper.py
  interpreter: python      # python / python3 / bash / sh
  timeout: 30              # 1..600 秒，硬超时
  network: true            # 只有声明了才会拿到网络，默认 none
  params:
    url: {type: string, required: true}
    limit: {type: integer, default: 20}
    verbose: {type: boolean, default: false}
  artifacts:               # 可选：产出文件的文件名模式（相对 /output）
    - "*.png"
---
```

`runtime` 声明写坏了（超时越界、解释器不认识、参数名非法、`entry` 指向目录外）只让**这份
技能不可执行**，正文照旧可读，进程照旧起来——但会留一条 ERROR，因为「配了却没生效」比
「明确不支持」更难查。

## 参数：模型只能填值

`params` 的类型、默认值、是否必填全来自技能文件，工具参数只能提供**值**：

- `string` / `integer` / `number` 拼成 `--名字 值`；类型不对**直接报错**，不 `str()` 一下
  塞进命令行（`--limit 10 条` 进了脚本就是死循环）；
- `boolean` 为真时补一个 `--name` 开关，为假干脆不出现；
- 多传未声明的参数直接失败，并列出可用参数名。

命令的**形状**因此是固定的：解释器、入口脚本、超时、参数名都来自技能文件，模型改不了。

## 产物（`runtime.artifacts`）

声明了才会在容器里多挂一个**可写**的 `/output` 目录，执行完按模式收回文件、存进产物库，
模型拿到的是带下载地址的产物，不是一段 base64。

为什么必须声明而不是“有就收”：

- 不声明时容器**没有**任何可写位置（根文件系统只读），脚本想写也写不出去——这是故意的；
- 全收会把脚本顺手写的中间文件（日志、临时 csv）也塞进用户的下载列表；
- 声明了却没收到文件时，工具会返回一条 `warning` 指引脚本写到 `/output`——
  不提醒的话模型会以为文件已经给用户了。

体积上限就是产物库的 `MAX_BYTES`（1MB/个）：要导大数据该走 ERP 的导出接口，不是沙箱。

## 体积上限

| 对象 | 上限 | 超了怎么办 |
|---|---|---|
| 正文 | 64 KiB | **跳过这份技能并记 ERROR** |
| 单个资源 | 1 MiB | 报错，提示把需要的那段另存为小文件 |
| 单次资源返回 | 16000 字符（默认 12000） | 按 `offset` 分片续读 |
| 系统提示索引 | 8000 字符 | 提示用 `list_skills` 搜索翻页 |
| `run_skill` 输出 | 8000 字符 | 截断（输出是给模型看的，不是文件） |

正文**不截断**：按半份手册办事比没有手册更危险，而悄悄截掉的那半份是最难发现的坏。

## 子 Agent

子 Agent 拿到同样的读取工具（`list_skills` / `read_skill` / `read_skill_resource`），
提示词里也留同样的槽位、挂同样的中间件——否则它手里有 `read_skill` 却不知道读哪一份。
`run_skill` 仍在 `SUBAGENT_DENIED` 里：在子图里跑脚本只会把「子任务失败」变成一个很难
解释的空结论。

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
| 符号链接 | 资源列表与读取都不收符号链接（指到目录外就等于绕过白名单） |
| 复用的容器拿不到挂载 | 预热池明确拒绝 `mount`（容器不重启，挂不进去）：要读资源就一次性容器 |
| 坏文件拖垮启动 | 单份技能解析失败只跳过它并记 ERROR，进程照常起 |
| 产物无处可写 | 只有声明 `runtime.artifacts` 才挂可写 `/output`；不声明就没有写出口 |
| 产物静默丢失 | 没配产物存储时 `run_skill` 报错，不假装文件已提供 |

资源只发明文文本（`.md`/`.csv`/`.py`/`.json` 等）并跳过 `credentials.json`、`secrets.json`、
`.env` 这类凭证名：这份列表会直接展给模型，读得到就等于泄漏。

## 自检

```bash
cd backend
uv run python -m evals.skills.lint                      # 体检（退出码 1 = 有问题，可进 CI）
uv run python -m evals.skills.lint --json               # 机器可读
uv run python -m evals.skills.run --budget-only         # 只算 prompt 预算，不花钱
uv run python -m evals.skills.run --limit 5             # 两臂对照（需 DEEPSEEK_API_KEY）
uv run pytest tests/unit/agent/test_skills.py -q        # 单测
```

**体检**（`evals/skills/lint.py`）逐份报 `OK/FAIL` + `runtime/prose` 标签，查五件事：
front-matter 必填且 name 不重复、`runtime` 可解析且 entry 存在（不是符号链接）、
**声明的参数脚本真的认识**（只声明不实现 = 模型传了也不生效）、正文**代码片段**里引用的
本地文件与 `/skill/...` 路径存在、正文引用的工具名都注册过（最后一项是本项目的加码）。

**评测**（`evals/skills/run.py`）是两个对照臂：

| 臂 | system prompt | 说明 |
|---|---|---|
| `full` | 全部技能正文 | 旧做法 |
| `index` | `index_prompt()` 那一段（线上真正注入的） | 现在做法 |

同一批任务、同一个模型、温度 0、64 token，判定器不看模型只看 JSON 里的技能名，
所以结论可复核。指标：选对比例（按分组展开）、system 字符数、耗时、token。

当前预算（10 份技能）：全量 3654 字符，目录 908 字符（省 76%），
目录 + 读一份正文均值 1273 字符。

用 deepseek 跑的一次结果（51 条任务、温度 0、单次运行，只作趋势参考）：

| 臂 | 选对 | system 字符 | tokens | 耗时 |
|---|---:|---:|---:|---:|
| `full` | 46/51 | 3,912 | 112,427 | 44s |
| `index` | **51/51** | 908 | **26,254** | 41s |

`full` 臂漏的 5 条集中在“地址清单/供应商评估”这几类长正文手册上（`supplier-price-urls`
3 条错 2 条），还有一条负例被误判成 `inventory-replenish`；`index` 臂这批全对。
可以说的是“省 token 且这次没有掉准确率”，不是“准确率提升”——单次运行不足以支撑后者。

单测覆盖：仓库自带技能可解析、名字非法/缺 description/正文为空/正文超限会被跳过、
索引里没有正文、嵌套布局与子目录资源、资源越界与符号链接被拒、`list_skills` 分页与
关键词筛选、`read_skill_resource` 按 offset 续读、`run_skill` 的参数类型与默认值、
解释器与超时透传、产物按模式收集与存储、槽位填充与热更新；评测侧覆盖判定器、
预算算术、两臂构造、单条失败不毁整轮、无密钥时退出码 2。
