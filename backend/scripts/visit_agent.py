"""一次性巡检：Agent 全链路（工具、沙箱、图表、审批、产物、记忆）。

前提：栈已起，且 LLM_BASE_URL 指向一个可用的 OpenAI 兼容端点。
"""

import asyncio
import contextlib
import json
import os

import httpx

API = os.environ.get("API_BASE", "http://127.0.0.1:8000")
rows: list[tuple[str, str, str]] = []


def show(name: str, ok: bool, note: str = "") -> None:
    rows.append((name, "PASS" if ok else "FAIL", note))


async def turn(c: httpx.AsyncClient, message: str, session_id: str | None = None) -> dict:
    """跑一回合，把 SSE 帧收成 {事件名: [data...]}。"""
    out: dict[str, list[dict]] = {}
    payload = {"message": message, "user_id": "巡检"}
    if session_id:
        payload["session_id"] = session_id
    async with c.stream("POST", "/api/chat", json=payload) as r:
        r.raise_for_status()
        event = ""
        async for line in r.aiter_lines():
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                raw = line[5:].strip()
                try:
                    out.setdefault(event, []).append(json.loads(raw))
                except json.JSONDecodeError:
                    out.setdefault(event, []).append({"raw": raw})
    return out


def tools_called(events: dict) -> list[str]:
    return [t.get("name", "?") for t in events.get("tool_start", [])]


def final_answer(events: dict) -> str:
    done = events.get("done", [])
    return done[-1].get("answer", "") if done else ""


async def main() -> None:
    async with httpx.AsyncClient(base_url=API, timeout=300.0) as c:
        # ---------- 1. 基础问答 + 工具 + 评审 ----------
        e = await turn(c, "现在有哪些零件低于安全库存？")
        names = tools_called(e)
        ok = (
            "inventory_warning" in names
            and bool(final_answer(e))
            and bool(e.get("review"))
            and bool(e.get("done"))
        )
        show(
            "基础问答（工具+评审）",
            ok,
            f"工具={names} 评审={bool(e.get('review'))} 答案 {len(final_answer(e))} 字",
        )
        session = e["start"][-1]["sessionId"] if e.get("start") else None

        # ---------- 2. 沙箱算数 ----------
        e = await turn(c, "用 python 算一下 1234 乘 5678 等于多少，不要自己心算", session)
        names = tools_called(e)
        ans = final_answer(e).replace(",", "").replace("，", "")
        show(
            "沙箱 run_python",
            "run_python" in names and "7006652" in ans,
            f"工具={names} 含正确结果={'7006652' in ans}",
        )

        # ---------- 3. 图表（json 格式，不值得为它有 matplotlib） ----------
        e = await turn(c, "把低于安全库存的零部件画成柱状图，用 format=json 返回给前端", session)
        names = tools_called(e)
        show("图表 render_chart(json)", "render_chart" in names, f"工具={names}")

        # ---------- 4. 文档/表格产物 ----------
        e = await turn(c, "把刚才那 3 条低库存记录导出成一个表格文件，我要下载", session)
        names = tools_called(e)
        # 产物按归属人隔离，查的时候必须带上与会话相同的 user_id
        arts = await c.get("/api/artifacts", params={"user_id": "巡检"})
        records = arts.json().get("records", []) if arts.status_code == 200 else []
        download = b""
        if records:
            got = await c.get(f"/api/artifacts/{records[0]['id']}", params={"user_id": "巡检"})
            download = got.content
        show(
            "产物导出（表格/文档）",
            ("table" in " ".join(names) or "document" in " ".join(names))
            and bool(records)
            and len(download) > 0,
            f"工具={names} 产物数={len(records)} 下载={len(download)}B",
        )

        # ---------- 5. 长期记忆 ----------
        e1 = await turn(c, "记住：以后所有报表都用柱状图，不要用饼图", session)
        e2 = await turn(c, "我之前说的报表偏好是什么？", session)
        show(
            "长期记忆 remember→read_memory",
            e2.get("review") is not None and bool(final_answer(e2)),
            f"写入工具={tools_called(e1)} 读取工具={tools_called(e2)}",
        )

        # ---------- 6. 写操作审批（HITL） ----------
        e = await turn(c, "帮我给刹车总泵下一个采购单，数量 5，供应商随你挑合适的", session)
        approval = e.get("approval", [])
        names = tools_called(e)
        show("写操作触发审批", bool(approval), f"审批事件={len(approval)} 已执行工具={names}")

        if approval:
            card = approval[-1]
            resume = await turn_vote(c, session, card)
            show("审批通过后继续执行", bool(resume.get("done")), f"后续工具={tools_called(resume)}")

    width = max(len(r[0]) for r in rows) + 2
    for name, verdict, note in rows:
        print(f"{verdict}  {name:<{width}} {note}")
    failed = [r for r in rows if r[1] == "FAIL"]
    print(f"\n{len(rows) - len(failed)}/{len(rows)} 通过")


async def turn_vote(c: httpx.AsyncClient, session_id: str, card: dict) -> dict:
    """批准最后一张审批卡，并把恢复后的流收成事件表。"""
    out: dict[str, list[dict]] = {}
    payload = {
        "session_id": session_id,
        "approval_id": card.get("approvalId"),
        "decision": "approve",
        "user_id": "巡检",
    }
    async with c.stream("POST", "/api/chat/approval", json=payload) as r:
        r.raise_for_status()
        event = ""
        async for line in r.aiter_lines():
            if line.startswith("event:"):
                event = line.split(":", 1)[1].strip()
            elif line.startswith("data:"):
                with contextlib.suppress(json.JSONDecodeError):
                    out.setdefault(event, []).append(json.loads(line[5:].strip()))
    return out


asyncio.run(main())
