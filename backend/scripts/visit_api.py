"""一次性巡检：HTTP 层（不依赖模型的部分），含 CORS、校验、会话 CRUD。"""

import asyncio
import json
import os

import httpx

API = os.environ.get("API_BASE", "http://127.0.0.1:8000")
rows: list[tuple[str, str, str]] = []


def show(name: str, ok: bool, note: str = "") -> None:
    rows.append((name, "PASS" if ok else "FAIL", note))


async def main() -> None:
    async with httpx.AsyncClient(base_url=API, timeout=60.0) as c:
        h = await c.get("/health")
        show("GET /health", h.status_code == 200, f"{h.status_code} {h.text[:40]}")

        r = await c.get("/ready")
        body = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        show(
            "GET /ready",
            r.status_code == 200,
            f"{r.status_code} {json.dumps(body, ensure_ascii=False)[:90]}",
        )

        # ---------- 会话 CRUD ----------
        new = await c.post("/api/sessions", json={"user_id": "巡检", "title": "巡检会话"})
        sid = new.json().get("id") or new.json().get("sessionId") if new.status_code < 300 else None
        show(
            "POST /api/sessions",
            new.status_code in (200, 201) and bool(sid),
            f"{new.status_code} id={sid}",
        )

        lst = await c.get("/api/sessions")
        listing = lst.json()
        count = len(listing.get("sessions", listing) if isinstance(listing, dict) else listing)
        show("GET /api/sessions", lst.status_code == 200, f"{lst.status_code} 共 {count} 条")

        if sid:
            one = await c.get(f"/api/sessions/{sid}")
            show("GET /api/sessions/{id}", one.status_code == 200, f"{one.status_code}")
            gone = await c.delete(f"/api/sessions/{sid}")
            show("DELETE /api/sessions/{id}", gone.status_code in (200, 204), f"{gone.status_code}")

        # ---------- 只读资源 ----------
        for path in ("/api/artifacts", "/api/traces", "/api/stats/routes", "/api/stats/sandbox"):
            resp = await c.get(path)
            show(f"GET {path}", resp.status_code == 200, f"{resp.status_code} {resp.text[:60]}")

        # ---------- 入参校验 ----------
        empty = await c.post("/api/chat", json={"message": ""})
        show("POST /api/chat 空消息", empty.status_code in (400, 422), f"{empty.status_code}")

        blank = await c.post("/api/chat", json={"message": "   \n  "})
        show("POST /api/chat 纯空白", blank.status_code in (400, 422), f"{blank.status_code}")

        long_msg = await c.post("/api/chat", json={"message": "x" * 4001})
        show("POST /api/chat 超长", long_msg.status_code in (400, 422), f"{long_msg.status_code}")

        # ---------- 审批/恢复：不存在或过期的审批必须给出可执行提示 ----------
        ap = await c.post(
            "/api/chat/approval",
            json={"session_id": "nope", "approval_id": "x", "decision": "approve"},
        )
        note = ""
        if ap.headers.get("content-type", "").startswith("application/json"):
            body = ap.json().get("error") or ap.json()
            note = (body.get("hint") or body.get("detail") or "")[:60]
        show(
            "POST /api/chat/approval 会话不存在",
            ap.status_code >= 400 and bool(note),
            f"{ap.status_code} {note}",
        )

        rs = await c.post(
            "/api/chat/resume", json={"session_id": "nope", "approval_id": "x", "data": {}}
        )
        show("POST /api/chat/resume 会话不存在", rs.status_code >= 400, f"{rs.status_code}")

        st = await c.get("/api/chat/nope/state")
        show("GET /api/chat/{id}/state 不存在", st.status_code >= 400, f"{st.status_code}")

        # ---------- CORS ----------
        pre = await c.options(
            "/api/chat",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "content-type",
            },
        )
        allow = pre.headers.get("access-control-allow-origin", "")
        show(
            "CORS preflight",
            pre.status_code in (200, 204) and allow in ("*", "http://localhost:3000"),
            f"{pre.status_code} allow-origin={allow}",
        )

        # 真实跨域响应也要带这个头，否则浏览器拿到响应也读不了
        cross = await c.get("/health", headers={"Origin": "http://localhost:3000"})
        show(
            "CORS 实际响应头",
            bool(cross.headers.get("access-control-allow-origin")),
            f"allow-origin={cross.headers.get('access-control-allow-origin')}",
        )

    width = max(len(r[0]) for r in rows) + 2
    for name, verdict, note in rows:
        print(f"{verdict}  {name:<{width}} {note}")
    failed = [r for r in rows if r[1] == "FAIL"]
    print(f"\n{len(rows) - len(failed)}/{len(rows)} 通过")


asyncio.run(main())
