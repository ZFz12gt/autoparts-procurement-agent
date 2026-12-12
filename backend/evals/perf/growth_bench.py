"""逐轮量化一次长会话：图状态、会话文档、checkpoint 落库量、真实模型用量。

    BENCH_MODEL=... BENCH_BASE_URL=... BENCH_API_KEY=... \
    MONGO_URI=mongodb://127.0.0.1:27017 MONGO_DB=autoparts_bench \
    uv run python -m evals.perf.growth_bench --turns 20 --tag before
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import os
import time
from pathlib import Path
from typing import Any

import httpx
from bson import BSON
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import BaseMessage
from langchain_deepseek import ChatDeepSeek
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from pymongo import MongoClient

from autoparts.agent import llm as llm_factory
from autoparts.agent.config import LlmProfile
from autoparts.api.app import create_app
from autoparts.settings import get_settings

RESULTS = Path(__file__).resolve().parent / "results"
QUESTION = "现在有哪些零件低于安全库存？"


def _env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"缺少环境变量 {name}")
    return value


def _text(message: BaseMessage) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False, default=str)


class Recorder(AsyncCallbackHandler):
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self._open: dict[str, dict[str, Any]] = {}

    async def on_chat_model_start(
        self,
        serialized: dict[str, Any],
        messages: list[list[BaseMessage]],
        *,
        run_id: Any,
        **kwargs: Any,
    ) -> None:
        record = {
            "messages": sum(len(batch) for batch in messages),
            "chars": sum(len(_text(item)) for batch in messages for item in batch),
            "input_tokens": 0,
            "output_tokens": 0,
            "seconds": 0.0,
        }
        self._open[str(run_id)] = record
        self.calls.append(record)

    async def on_llm_end(self, response: Any, *, run_id: Any, **kwargs: Any) -> None:
        record = self._open.pop(str(run_id), None)
        if record is None:
            return
        message = response.generations[0][0].message if response.generations else None
        usage = getattr(message, "usage_metadata", None) or {}
        if not usage:
            usage = (response.llm_output or {}).get("token_usage") or {}
        record["input_tokens"] = int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0)
        record["output_tokens"] = int(
            usage.get("output_tokens") or usage.get("completion_tokens") or 0
        )


RECORDER = Recorder()


def install_model() -> None:
    model_name = _env("BENCH_MODEL")
    base_url = _env("BENCH_BASE_URL")
    api_key = _env("BENCH_API_KEY")

    def build(profile: LlmProfile, settings: Any = None) -> Any:
        kwargs: dict[str, Any] = {
            "model": model_name,
            "api_key": api_key,
            "base_url": base_url,
            "max_tokens": profile.max_tokens,
            "streaming": True,
            "stream_usage": True,
            "callbacks": [RECORDER],
        }
        if profile.temperature is not None:
            kwargs["temperature"] = profile.temperature
        return ChatDeepSeek(**kwargs)

    llm_factory.build_chat_model = build


async def _turn(
    client: httpx.AsyncClient, payload: dict[str, Any]
) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    async with client.stream("POST", "/api/chat", json=payload, timeout=300) as response:
        name: str | None = None
        async for line in response.aiter_lines():
            if line.startswith("event: "):
                name = line.removeprefix("event: ")
            elif line.startswith("data: ") and name:
                events.append((name, json.loads(line.removeprefix("data: "))))
                name = None
    return events


def _collection_bytes(database: Any, name: str, thread_id: str) -> dict[str, int]:
    docs = 0
    size = 0
    cursor = database[name].aggregate(
        [
            {"$match": {"thread_id": thread_id}},
            {"$project": {"size": {"$bsonSize": "$$ROOT"}}},
            {"$group": {"_id": None, "docs": {"$sum": 1}, "size": {"$sum": "$size"}}},
        ]
    )
    for row in cursor:
        docs = int(row["docs"])
        size = int(row["size"])
    return {"docs": docs, "bytes": size}


def _first(events: list[tuple[str, dict[str, Any]]], wanted: str) -> dict[str, Any]:
    for name, data in events:
        if name == wanted:
            return data
    return {}


async def run(args: argparse.Namespace) -> None:
    install_model()
    settings = get_settings()
    if not settings.mongo_uri:
        # 压测要读 checkpoint 体积，内存存储量不出来
        raise SystemExit("缺少 MONGO_URI")
    mongo = MongoClient(settings.mongo_uri, serverSelectionTimeoutMS=5000)
    database = mongo[settings.mongo_db]

    RESULTS.mkdir(parents=True, exist_ok=True)
    out = RESULTS / f"{args.tag}.csv"
    app = create_app(settings=settings)
    rows: list[dict[str, Any]] = []
    session_id = ""
    question = args.question
    dead_at = 0
    cumulative = {"input_tokens": 0, "output_tokens": 0, "checkpoint_bytes": 0, "state_bytes": 0}

    async with app.router.lifespan_context(app):
        graph = app.state.context.agent.graph
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://bench") as client:
            for turn in range(1, args.turns + 1):
                before = len(RECORDER.calls)
                started = time.perf_counter()
                events = await _turn(
                    client,
                    {
                        "message": question,
                        "session_id": session_id or None,
                        "user_id": f"bench-{args.tag}",
                    },
                )
                elapsed = time.perf_counter() - started
                session_id = session_id or str(_first(events, "start").get("sessionId", ""))

                calls = RECORDER.calls[before:]
                snapshot = await graph.aget_state({"configurable": {"thread_id": session_id}})
                values = dict(snapshot.values or {})
                messages = list(values.get("messages") or [])
                state_bytes = len(JsonPlusSerializer().dumps_typed(values)[1])
                document = database["conversations"].find_one({"_id": session_id}) or {}
                stored = list(document.get("messages") or [])
                checkpoints = _collection_bytes(database, "checkpoints", session_id)
                writes = _collection_bytes(database, "checkpoint_writes", session_id)
                error = _first(events, "error")

                input_tokens = sum(item["input_tokens"] for item in calls)
                output_tokens = sum(item["output_tokens"] for item in calls)
                heaviest = max(calls, key=lambda item: item["messages"], default={})
                tool_calls = sum(
                    len(getattr(item, "tool_calls", []) or []) for item in messages
                )
                repeats = sum(1 for item in messages if question in _text(item))
                row = {
                    "turn": turn,
                    "state_messages": len(messages),
                    "state_ai": sum(1 for item in messages if type(item).__name__ == "AIMessage"),
                    "state_tool_calls": tool_calls,
                    "state_question_copies": repeats,
                    "store_messages": len(stored),
                    "store_bytes": len(_dumps(document)),
                    "state_bytes": state_bytes,
                    "model_calls": len(calls),
                    "prompt_messages": heaviest.get("messages", 0),
                    "prompt_chars": heaviest.get("chars", 0),
                    "input_tokens": input_tokens,
                    "output_tokens": output_tokens,
                    "checkpoint_docs": checkpoints["docs"],
                    "checkpoint_bytes": checkpoints["bytes"],
                    "checkpoint_write_docs": writes["docs"],
                    "checkpoint_write_bytes": writes["bytes"],
                    "seconds": round(elapsed, 3),
                    "error": error.get("message", ""),
                }
                rows.append(row)
                for key, value in (
                    ("input_tokens", input_tokens),
                    ("output_tokens", output_tokens),
                    ("checkpoint_bytes", checkpoints["bytes"] + writes["bytes"]),
                    ("state_bytes", state_bytes),
                ):
                    cumulative[key] += value
                _write(out, rows)
                _print_row(row, cumulative)

                if error and "上限" in str(error.get("message", "")):
                    dead_at = dead_at or turn
                    if turn >= dead_at + 1:
                        break

    _summary(rows, cumulative, dead_at, out)


def _dumps(document: dict[str, Any]) -> bytes:
    return BSON.encode(document)


def _write(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _print_row(row: dict[str, Any], cumulative: dict[str, int]) -> None:
    error = row["error"][:40]
    print(
        f"{row['turn']:>3} | state {row['state_messages']:>4} (AI {row['state_ai']:>3}, "
        f"重复提问 {row['state_question_copies']:>2}) | store {row['store_messages']:>3} | "
        f"prompt {row['prompt_messages']:>3} 条/{row['prompt_chars']:>6} 字 | "
        f"c {row['model_calls']} 次 | "
        f"in {row['input_tokens']:>6} tok | ckpt {row['checkpoint_bytes'] / 1024:>7.1f} KB | "
        f"{row['seconds']:>6.2f}s {error}",
        flush=True,
    )


def _summary(
    rows: list[dict[str, Any]], cumulative: dict[str, int], dead_at: int, out: Path
) -> None:
    if not rows:
        return
    first, tail = rows[0], rows[-1]
    print("\n== 汇总 ==")
    print(f"轮数: {len(rows)}  会话报废轮次: {dead_at or '未报废'}")
    print(
        f"state 消息: 第1轮 {first['state_messages']} "
        f"→ 第{tail['turn']}轮 {tail['state_messages']}"
    )
    print(
        f"单轮 model prompt: 第1轮 {first['prompt_messages']} 条 / {first['prompt_chars']} 字 "
        f"→ 第{tail['turn']}轮 {tail['prompt_messages']} 条 / {tail['prompt_chars']} 字"
    )
    print(
        f"单轮 input_tokens: 第1轮 {first['input_tokens']} "
        f"→ 第{tail['turn']}轮 {tail['input_tokens']}"
    )
    print(
        f"累计 input_tokens {cumulative['input_tokens']} / "
        f"output_tokens {cumulative['output_tokens']}"
    )
    print(
        f"state 字节: {tail['state_bytes'] / 1024:.1f} KB   "
        f"checkpoint 累计落库 {cumulative['checkpoint_bytes'] / 1024:.1f} KB"
    )
    print(f"store 文档 {tail['store_messages']} 条 / {tail['store_bytes']} 字节")
    print(f"CSV: {out}")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--turns", type=int, default=20)
    parser.add_argument("--tag", default="run")
    parser.add_argument("--question", default=QUESTION)
    asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    main()
