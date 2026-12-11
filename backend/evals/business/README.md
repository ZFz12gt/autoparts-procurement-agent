# 业务评测集

```bash
cd backend
uv run python -m evals.business.run              # dry-run：验证评测管线（18 条）
uv run python -m evals.business.run --extended   # 加上边界集（36 条）
uv run python -m evals.business.run --save       # 落盘到 results/<mode>-<时间>/
```

## 落盘长什么样

`--save` 写的是**一个目录**，五份文件各回答一个问题：

| 文件 | 回答 |
|---|---|
| `dataset.json` | 这次考的题（含 note：每条在防什么退化） |
| `manifest.json` | 什么时候、什么模式、跑了多少条、过了多少 |
| `results.jsonl` | 逐条结果，一行一条，方便 grep |
| `summary.json` | 组件指标（通过率之外还差在哪） |
| `report.md` | 给人看的那一份 |

为什么要快照题目：半年后回来看结果，最常问的是「当时跑的是哪套题」。
`results.jsonl` 里只有 id，而 id 在 `dataset.py` 里早改过几轮了。

## 两种模式

| 模式 | 模型 | 衡量什么 |
|---|---|---|
| `dry-run`（默认） | 脚本化假模型 | 评测管线本身：数据集跑得通、打分器判得对、报告出得来 |
| `live` | 真模型（需 `DEEPSEEK_API_KEY`） | 模型在这 7 个采购场景上答得怎么样 |

**dry-run 通过不代表模型好**，只代表评测这套东西没坏。报告第一行就写着这句话。

## 打分

一条案例算通过，要同时满足：

1. 没有异常；
2. 期望的工具都调到了（`expect_tools`）；
3. 回答里出现了必须提到的词/数字（`must_mention`）。

只查工具 → 工具调对了但答案胡编也能过；只查关键词 → 工具调错也能拼出答案。
两个一起卡，才拦得住「看起来对」。

## 为什么不在 CI 里跑

模型输出有噪声，一条案例偶尔翻车不该阻断合并。评测看趋势，测试看对错。

## 数据集怎么加

`dataset.py` 里加一条 `EvalCase`。挑选原则：**一条链路一个案例**，重复同类没有信息量。
`note` 写清这条在防什么退化——半年后回来看，没有 note 的案例没人敢删。
