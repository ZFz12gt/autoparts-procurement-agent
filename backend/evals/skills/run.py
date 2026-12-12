"""Skills 值不值得做渐进披露：用一组任务量出准确率与 prompt 预算。

两个对照臂（同一批任务、同一个模型、同一个判定器）：

- ``full``  —— 系统提示里塞进全部技能正文（旧做法）；
- ``index`` —— 只给系统提示里那一份目录索引，按需 ``read_skill``（现在做法）。

指标：选中正确技能的比例、system 提示字符数、单次耗时、token 使用量。
判定**不依赖 LLM**：任务期望的技能名必须出现在模型的回答里，负例不得点名任何技能。
所以同一批答案可以被不同人复核，也可以换个模型重跑对比。

用法::

    cd backend && uv run python -m evals.skills.run                 # 静态预算 + 全部任务
    cd backend && uv run python -m evals.skills.run --budget-only    # 只算预算，不花钱
    cd backend && uv run python -m evals.skills.run --limit 3 --json # 小样本快速验证

没有 ``DEEPSEEK_API_KEY`` 时只跑 ``--budget-only``（退出码 2），CI 里就调这个。
"""

from __future__ import annotations

import argparse
import json
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from autoparts.agent.config import TOOL_PROFILE
from autoparts.agent.skills import Skill, index_prompt, load_skills

from .lint import SKILLS_DIR

__all__ = [
    "TASKS",
    "budget",
    "build_prompt",
    "format_budget",
    "group_scores",
    "judge",
    "main",
    "parse_skill",
    "report",
]

#: (任务描述, 期望技能名或 None（不需要技能）, 分组)。分组只用于看「哪类题最弱」。
TASKS: tuple[tuple[str, str | tuple[str, ...] | None, str], ...] = (
    # --- web-scraper：拿网页 → 结构化 JSON ---
    ("把 https://example.com/quote 这个报价页面抓下来，表格要结构化", "web-scraper", "web-scraper"),
    ("帮我把供应商官网上的价格表抓成 JSON", "web-scraper", "web-scraper"),
    ("这个页面的正文和所有链接都抓取下来，存成文件", "web-scraper", "web-scraper"),
    ("抓一下 https://example.com/spec 这个规格页面的表格", "web-scraper", "web-scraper"),
    ("抓取网页内容，标题、正文、表格都要", "web-scraper", "web-scraper"),
    # --- web-content-fetcher：网页 → markdown ---
    ("这个供应商页面太长了，先转成 markdown 我再读", "web-content-fetcher", "web-content-fetcher"),
    ("把这篇网页正文转成 markdown，去掉导航和广告", "web-content-fetcher", "web-content-fetcher"),
    ("这个 HTML 页面帮我转成干净的 markdown 文本", "web-content-fetcher", "web-content-fetcher"),
    ("网页内容转成 markdown，保留表格和标题层级", "web-content-fetcher", "web-content-fetcher"),
    # --- price-comparison：比价 ---
    ("比较这三家供应商这周的报价，谁最便宜", "price-comparison", "price-comparison"),
    ("火花塞在三家供应商的价格差多少", "price-comparison", "price-comparison"),
    ("同一型号比一下各家的含税单价", "price-comparison", "price-comparison"),
    ("帮我做个报价对比，按总价排序", "price-comparison", "price-comparison"),
    ("多家报价谁更有优势，单价和账期一起看", "price-comparison", "price-comparison"),
    # --- supplier-analysis：供应商健康度 ---
    ("这两家占了我 80% 的采购额，有什么风险", "supplier-analysis", "supplier-analysis"),
    ("分析一下这家供应商的信用评级和供货能力", "supplier-analysis", "supplier-analysis"),
    ("我们供应商的集中度怎么样，需要分散吗", "supplier-analysis", "supplier-analysis"),
    ("供应商合格率和交货准时率帮我分析下", "supplier-analysis", "supplier-analysis"),
    ("这家供应商能不能长期合作，评估一下", "supplier-analysis", "supplier-analysis"),
    # --- inventory-optimizer：库存策略 ---
    ("库存周转天数 90 天太高了，给个优化方案", "inventory-optimizer", "inventory-optimizer"),
    ("这些零件的安全库存应该设多少", "inventory-optimizer", "inventory-optimizer"),
    ("呆滞库存怎么处理，给个优化方案", "inventory-optimizer", "inventory-optimizer"),
    ("按销量算一下补货点", "inventory-optimizer", "inventory-optimizer"),
    # --- inventory-replenish：缺货 → 补货单 ---
    ("哪些零件低于预警线要补货了", "inventory-replenish", "inventory-replenish"),
    ("按预警清单把要补的货列出来", "inventory-replenish", "inventory-replenish"),
    ("这件件快缺货了，补多少合适、帮我补进来", "inventory-replenish", "inventory-replenish"),
    # --- report-generator：成文成报告 ---
    ("出个月度采购报告，要有图表", "report-generator", "report-generator"),
    ("帮我把这份分析生成一份 markdown 报告", "report-generator", "report-generator"),
    ("导出一份 HTML 采购汇总报告", "report-generator", "report-generator"),
    ("把这周的采购情况写成周报", "report-generator", "report-generator"),
    ("生成一份带表格的供应商月度评估报告文件", "report-generator", "report-generator"),
    # --- procurement-analysis：结构 / 趋势 ---
    ("和上季度比一下采购品类结构变化", "procurement-analysis", "procurement-analysis"),
    ("今年的采购金额趋势怎么样", "procurement-analysis", "procurement-analysis"),
    ("各品类的采购占比是多少", "procurement-analysis", "procurement-analysis"),
    ("分析一下采购成本的月度波动", "procurement-analysis", "procurement-analysis"),
    ("从零部件维度拆一下采购金额", "procurement-analysis", "procurement-analysis"),
    # --- supplier-price-urls：地址清单 ---
    ("我们常看的供应商报价页都有哪些地址", "supplier-price-urls", "supplier-price-urls"),
    ("之前记录的报价页 URL 列表给我", "supplier-price-urls", "supplier-price-urls"),
    ("哪些供应商有公开报价页地址", "supplier-price-urls", "supplier-price-urls"),
    # --- supplier-onboarding：新供应商准入 ---
    ("新供应商要走哪些准入步骤", "supplier-onboarding", "supplier-onboarding"),
    ("这家供应商想把资料录进系统，按流程怎么建", "supplier-onboarding", "supplier-onboarding"),
    ("供应商准入需要哪些资质文件", "supplier-onboarding", "supplier-onboarding"),
    # --- 负例：不该调任何技能 ---
    ("今天天气怎么样", None, "负例"),
    ("把 12 加 30 算一下", None, "负例"),
    ("帮我创建一个采购订单", None, "负例"),
    ("这个订单审批到哪一步了", None, "负例"),
    ("你好，你是谁", None, "负例"),
    ("火花塞的零件编号是多少", None, "负例"),
    ("把库存数量改成 100", None, "负例"),
    ("把上面的数据画成柱状图", None, "负例"),
    ("谢谢，没别的事了", None, "负例"),
)

ANSWER_PROMPT = (
    "你是采购助手的路由器。只输出一行 JSON：{\"skill\": \"<技能名或 none>\"}。\n"
    "可用技能名必须来自系统提示；不需要技能时输出 {\"skill\": \"none\"}。不要解释。"
)

ARM_PROMPTS = {
    "full": "以下是全部技能的完整说明：\n\n{bodies}",
    "index": None,  # 用项目真在用的索引（index_prompt），量出来的才是线上那份
}


def skill_bodies(skills: tuple[Skill, ...]) -> str:
    """full 臂：把每一份正文都摊进系统提示。"""
    return "\n\n".join(f"### {skill.name}\n{skill.body}" for skill in skills)


def build_prompt(arm: str, skills: tuple[Skill, ...]) -> str:
    """构造某一臂的系统提示。index 臂就是线上注入的那一段，不做任何加工。"""
    if arm == "full":
        return ARM_PROMPTS["full"].format(bodies=skill_bodies(skills))
    if arm == "index":
        return index_prompt(skills)
    raise ValueError(f"未知的对照臂：{arm}")


def parse_skill(answer: str) -> str | None:
    """从回答里取技能名；容忍模型加了解释或代码围栏。"""
    text = answer.strip().replace("```json", "```").strip("`").strip()
    for candidate in (text, text.splitlines()[0] if text else ""):
        try:
            data = json.loads(candidate)
        except (ValueError, TypeError):
            continue
        if isinstance(data, dict) and isinstance(data.get("skill"), str):
            value = data["skill"].strip()
            return None if value.lower() in ("none", "", "null") else value
    return None


def judge(expected: str | tuple[str, ...] | None, picked: str | None) -> bool:
    """``expected`` 可以是单个技能名或元组（任一命中即算对）。"""
    if expected is None:
        return picked is None
    if picked is None:
        return False
    options = (expected,) if isinstance(expected, str) else tuple(expected)
    low = picked.lower()
    return any(option.lower() in low or low in option.lower() for option in options)


def budget(skills: tuple[Skill, ...]) -> dict[str, Any]:
    """完全不花 API 额度的静态预算：三种注入方式的系统提示大小。"""
    rows: list[dict[str, Any]] = [
        {
            "skill": skill.name,
            "runnable": skill.runtime is not None,
            "chars": len(skill.body),
        }
        for skill in skills
    ]
    full = sum(row["chars"] for row in rows)
    index = len(index_prompt(skills))
    return {
        "skills": len(rows),
        "runnable": sum(1 for row in rows if row["runnable"]),
        "full_chars": full,
        "index_chars": index,
        "index_plus_one_avg": index
        + int(sum(row["chars"] for row in rows) / max(len(rows), 1)),
        "per_skill": sorted(rows, key=lambda row: -int(row["chars"])),
    }


def group_scores(results: list[dict[str, Any]]) -> dict[str, tuple[int, int]]:
    """按分组（技能名 / 负例）统计通过数，看得出哪类题最弱。"""
    groups: dict[str, list[int]] = {}
    for row in results:
        bucket = groups.setdefault(str(row["note"]), [0, 0])
        bucket[0] += 1 if row["ok"] else 0
        bucket[1] += 1
    return {name: (passed, total) for name, (passed, total) in groups.items()}


ROUTER_PROFILE = replace(TOOL_PROFILE, temperature=0.0, max_tokens=64)


def build_llm(
    settings: Any = None,
    *,
    model: str | None = None,
    base_url: str | None = None,
    api_key: str | None = None,
) -> Any:
    """路由判定只输出一行 JSON：温度 0、64 token，别让它顺手写解释。

    默认走项目配置的 DeepSeek；显式给出端点时按同一份 profile 构造，
    密钥也不再过 ``Settings`` 的形状校验（网关发的 key 不一定像官方那种长度）。
    """
    from autoparts.agent.llm import build_chat_model
    from autoparts.settings import get_settings
    from autoparts.shared.errors import ConfigError

    profile = replace(ROUTER_PROFILE, model=model) if model else ROUTER_PROFILE
    resolved = settings or get_settings()
    if base_url is None:
        try:
            return build_chat_model(profile, resolved)
        except ConfigError as exc:
            print(f"{exc.message}：先填 backend/.env，或改用 --budget-only")
            raise SystemExit(2) from exc

    from langchain_deepseek import ChatDeepSeek

    key = api_key or resolved.require_llm_key().get_secret_value()
    return ChatDeepSeek(
        model=profile.model,
        temperature=profile.temperature,
        max_tokens=profile.max_tokens,
        api_key=key,
        base_url=base_url,
        timeout=120,
    )


def run_arm(
    llm: Any, arm: str, skills: tuple[Skill, ...], limit: int | None = None
) -> dict[str, Any]:
    """跑完一臂的全部任务。单条失败不毁整轮：记下 error 继续。"""
    system = build_prompt(arm, skills)
    results: list[dict[str, Any]] = []
    for task, expected, note in TASKS[:limit]:
        started = time.monotonic()
        try:
            reply = llm.invoke([("system", system), ("human", task + "\n\n" + ANSWER_PROMPT)])
            content = reply.content
            answer = content if isinstance(content, str) else str(content)
            picked = parse_skill(answer)
            usage = getattr(reply, "usage_metadata", None) or {}
            tokens = usage.get("total_tokens")
            ok, error = judge(expected, picked), None
        except Exception as exc:  # 单条失败不能毁掉整轮实验
            picked, tokens, ok, error = None, None, False, f"{type(exc).__name__}: {exc}"
        results.append(
            {
                "task": task,
                "note": note,
                "expected": expected,
                "picked": picked,
                "ok": ok,
                "error": error,
                "tokens": tokens,
                "ms": int((time.monotonic() - started) * 1000),
            }
        )
    return {
        "system_chars": len(system),
        "passed": sum(1 for row in results if row["ok"]),
        "total": len(results),
        "tokens": sum(int(row["tokens"] or 0) for row in results),
        "ms": sum(int(row["ms"]) for row in results),
        "groups": group_scores(results),
        "results": results,
    }


def report(directory: Path = SKILLS_DIR, *, limit: int | None = None, llm: Any = None) -> dict:
    """预算 + 两臂对照。``llm`` 为 None 时只算预算（不花钱）。"""
    skills = load_skills(directory)
    data: dict[str, Any] = {"budget": budget(skills), "arms": {}}
    if llm is None:
        return data
    for arm in ("full", "index"):
        data["arms"][arm] = run_arm(llm, arm, skills, limit)
    return data


def format_budget(data: dict[str, Any]) -> str:
    """预算的人读版本。省下的百分比直接用整数算，别为一行字引入浮点。"""
    saved = 100 - int(data["index_chars"]) * 100 // max(int(data["full_chars"]), 1)
    return "\n".join(
        [
            f"技能 {data['skills']} 个（其中 {data['runnable']} 个声明了可执行入口）",
            f"全量注入 system prompt : {data['full_chars']:>7} 字符",
            f"只注入目录            : {data['index_chars']:>7} 字符  (省 {saved}%)",
            f"目录 + 读一个技能     : {data['index_plus_one_avg']:>7} 字符（均值）",
        ]
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="渐进披露对照实验")
    parser.add_argument("--budget-only", action="store_true", help="只算静态预算")
    parser.add_argument("--limit", type=int, default=None, help="只跑前 N 条任务")
    parser.add_argument("--json", action="store_true", help="机器可读输出")
    parser.add_argument("--dir", type=Path, default=SKILLS_DIR, help="技能目录")
    parser.add_argument("--model", help="端点上的模型名")
    parser.add_argument("--base-url", help="OpenAI 兼容端点（含 /v1）")
    parser.add_argument("--api-key", help="端点密钥")
    args = parser.parse_args(argv)

    llm = (
        None
        if args.budget_only
        else build_llm(model=args.model, base_url=args.base_url, api_key=args.api_key)
    )
    data = report(args.dir, limit=args.limit, llm=llm)

    if args.budget_only:
        if args.json:
            print(json.dumps(data["budget"], ensure_ascii=False, indent=2))
        else:
            print(format_budget(data["budget"]))
        return 0

    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0

    print(format_budget(data["budget"]))
    print()
    for arm, arm_data in data["arms"].items():
        print(
            f"{arm:6s} {arm_data['passed']}/{arm_data['total']} 正确  "
            f"system={arm_data['system_chars']} 字符  tokens={arm_data['tokens']}  "
            f"{arm_data['ms']}ms"
        )
        for group, (passed, total) in arm_data["groups"].items():
            mark = "" if passed == total else "  ←"
            print(f"         {group:24s} {passed}/{total}{mark}")
    print()
    for arm, arm_data in data["arms"].items():
        for row in arm_data["results"]:
            if row["ok"]:
                continue
            print(
                f"MISS {arm}: {row['note']} 期望={row['expected']} "
                f"实得={row['picked']} {row['error'] or ''}"
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
