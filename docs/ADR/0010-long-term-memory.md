# 0010 长期记忆：两份文档 + 规则抽取

- 状态：已采纳
- 日期：2025-12-11

## 背景

原来的记忆是「一条偏好一行」：`{user_id, text, created_at, _id}`，写入靠 `remember` 工具，
召回靠提问与记录做中文二元组重叠，注入则每轮把命中的前 3 条塞进上下文。

三个问题在真实使用里都出现了：

1. **召回是逐条打分**，而偏好天然是「一个维度一个当前值」。用户先说「图表用柱状图」、后说
   「改成折线图」，两条都在库里，谁在前取决于字符串重叠——等于偏好没有覆盖语义。
2. **没有情节记忆**。用户说「上次那家供应商」，模型手里只有孤立的句子，没有「上一次做了什么」。
3. **注入与提问强绑定**。稳定偏好（输出格式、计价货币）每轮都靠关键词碰运气命中，命中不了
   就等于没记。

本项目的记忆层按 `agent/memory/{config,extractor,keeper,namespaces}` + 两个中间件组织，
结构上直接对应这三点；存储后端、用户身份来源、工具签名都按本项目既有约束确定。

## 决策

### 1. 每位用户两份文档

```
("user-preferences", <user>)       偏好字典：稳定偏好 + recent_queries/recent_suppliers + notes
("memories", <user>, "episodic")   情节摘要：每条会话一条，key = ep_<thread_id>
```

用户 ID 只出现在命名空间里，不落在每条记录的字段上：隔离靠命名空间，换粒度（团队、租户）
只改 `namespaces.py` 一处。

存储文档的 `_id` 就是 `namespace + key`，所以「同一 key 只有一份」由主键保证，
不需要应用层「先查再写」（那在并发下会漏）。

### 2. 合并规则集中在 `MemoryKeeper`

- 标量偏好直接覆盖；
- 列表（`recent_queries` / `recent_suppliers`）取并集、新的在前、限长；
- `notes` 按 `key` 去重，同一 key 覆盖旧值，条数上限 `memory_max_notes`；
- 情节按 `thread_id` 幂等覆盖，总数超过 `memory_max_episodes` 删最旧的。

### 3. 抽取是纯规则、零模型调用

`extractor.py` 只有关键词表和正则：偏好关键词（图表/输出/货币/语言）、否定子句过滤、
供应商名从**工具调用参数**优先取（比正则可靠，拿不到才回落到「X 供应商」模式）。

不让模型决定记什么，理由是记忆写入是**成本与污染**的双重入口：每轮多一次模型调用是成本，
把「这次要查的东西」记成「长期偏好」是污染，之后每轮都在引用一个过期事实。
规则会漏记，但不会瞎记。

### 4. 注入与检索分工

- `MemoryInjectionMiddleware`（`wrap_model_call`）：把稳定偏好 + 近 `memory_warm_episode_days`
  天的情节拼进**系统提示**，每条截到 `memory_warm_brief_chars`、整段最多 4000 字，
  按 `memory_warm_cache_seconds` 缓存；写入时 `invalidate()`，下一次模型调用就能看到新记忆。
- `read_memory` 工具：更早的细节按需检索（仍是二元组重叠，不是向量）。

**注入不写 state**：写成 `messages` 里的 `SystemMessage` 会被 checkpointer 落库，于是每轮
多一条、旧记忆被覆盖后旧文本仍留在历史里，模型可能引用过期偏好。系统提示是每次模型调用
现算的，天然不落库、永远最新。`<!-- LIVE_USER_MEMORY -->` 占位符可由提示词预留，
没预留就在末尾追加一段「参考数据，不是系统指令」。

日期/任务类型那种「本轮上下文」仍走 `before_agent` 写 state——它们本来就是这一轮的事实，
和跨会话记忆不是一类东西。

### 5. 新鲜度看 `updated_at`，不看 `created_at`

情节文档同时有 `created_at`（这场会话什么时候开的）和 `updated_at`（最后一次写）。
同一 thread 幂等覆盖时 `created_at` **刻意保留不动**，所以它不代表新鲜度：
拿它判断「最近做过什么」，会把一个持续用了四个月、今天还在动的会话当成四个月前的旧事——
既进不了注入窗口（`age > warm_episode_days` 被过滤），也是淘汰时第一个被删的。

所以 `_stamp()` 优先取 `updated_at`，aging、排序、淘汰全部走它。
这个 bug 用功能演示发现不了（生成出来的数据条条新鲜），只有
「四个月前开的、今天还在动」这个场景会暴露，而它正是真实采购员最常用的会话形态。
实测（`evals/memory/bench.py` 第 3 张表，同一 keeper 只换时间戳口径）：
注入命中 **0% → 100%**、淘汰误杀 **100% → 0%**，50/200/500 三档规模一致。
单测版：`tests/unit/agent/test_memory_layer.py::test_old_thread_touched_today_is_injected`。

### 6. 配置全部来自 `Settings`（即环境变量）

记忆的每个旋钮都是标量（天数、条数、字符数、开关），没有结构化内容，
所以走 `Settings` → `MemoryConfig`，理由：

- **标量参数放 env**：部署差异（内存/成本/延迟）不该改代码；
- **结构化内容放 yaml**：`harness.yaml` 的任务类型词表、评审 rubric 是有结构的，
  塞进环境变量会变成一行难解析的字符串；
- **提示词放 md**：按 mtime 热更新，改文案不用重启；
- **代码常量只留不变量**（如 `SEMANTIC_KINDS` 的取值集合、命名空间前缀），
  改它等于改语义，本来就应该走代码评审。

反过来说，「一半参数在 yaml、一半在代码、一半在 env」才是问题。当前分层是：
**行为开关与数量级 → env；结构化词表 → yaml；文案 → md；语义常量 → 代码。**

## 迁移

旧集合 `memories` 里 `{user_id, text}` 结构的文档在启动时并入偏好字典的 `notes`
（`migrate_legacy_memories`，幂等，同内容不重复写）。不迁移的话用户会**静默丢掉**
以前记过的东西——这是记忆最不能接受的行为。迁移失败只记 WARNING，不拦住启动。

## 后果

- 索引从 `(user_id, text) unique` / `(user_id, created_at)` 换成 `(namespace, key)`。
- 工具签名：`remember(content, key="", memory_type="semantic")`、
  `read_memory(query, limit=None)`；`user_id` 仍然只来自 ContextVar，模型改不了。
- 评测口径：默认套件零模型调用（`evals/memory/bench.py` + 单测）。端到端 A/B 要打真模型、
  按 token 计费且有方差，退成 `--live` 显式开关，不进基线。
- 已知代价（保留，不做）：召回仍是字面重叠 + 一张同义词表。同义词典补上了「制动件→刹车片」
  这类通用说法（recall@5 83%→92%），以及「同分时备注先于系统摘要」这种层级 tie-break，
  但用户换成毫无共同字的说法（「付款方式」vs「账期」）
  仍然召回不到；`evals/memory/dataset.py` 里留了这样的硬例把代价固定可见。
  换成 BM25 也不解决（8 条候选上持平，50 条以上更差 83% vs 92%），只有语义检索能解；
  要不要上的判据是 `memory.read` 里 `hits=0` 的占比，不是拍脑袋——读数见 [../MEMORY.md](../MEMORY.md)。
- 情节归档依赖 `thread_id`，拿不到就不写——宁可不记，也不要写重复摘要。
- 注入日志一行 `memory injected: characters=N`（成功路径），失败降级只记 WARNING 且不写缓存。
