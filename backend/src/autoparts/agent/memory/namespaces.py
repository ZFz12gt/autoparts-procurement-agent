"""Store 命名空间。

    ("user-preferences", <user_id>)      偏好字典（注入 system_prompt）
    ("memories", <user_id>, "episodic")  情节摘要（每条会话一条）
    ("memories", "org", "policies")      组织级只读策略（预留）

命名空间就是「谁能看到这条记忆」的唯一定义：用户 ID 只出现在这里，不散落在
每条记录的字段上——换一种隔离粒度（团队、租户）时只改这一个文件。
"""

from __future__ import annotations

ROOT = "memories"

#: ``remember`` 工具接受的种类（是记录的 kind，不是命名空间）
SEMANTIC_KINDS = {"semantic", "procedural"}
EPISODIC = "episodic"
PROCEDURAL = "procedural"
POLICIES = "policies"

ORG_ID = "org"
PREFERENCES_ROOT = "user-preferences"
PREFERENCES_KEY = "preferences"
EPISODIC_KEY_PREFIX = "ep_"


def preferences_ns(user_id: str) -> tuple[str, str]:
    return (PREFERENCES_ROOT, user_id or "default_user")


def episodic_ns(user_id: str) -> tuple[str, str, str]:
    return (ROOT, user_id or "default_user", EPISODIC)


def org_policies_ns() -> tuple[str, str, str]:
    return (ROOT, ORG_ID, POLICIES)


def parse(namespace: object) -> dict[str, str | bool]:
    """把命名空间解析成结构化信息，解析不出来时给出安全的默认值。"""
    raw = namespace if isinstance(namespace, (list, tuple)) else ()
    parts = [str(part) for part in raw]
    return {
        "root": parts[0] if parts else "",
        "scope": parts[1] if len(parts) > 1 else "",
        "type": parts[2] if len(parts) > 2 else "",
        "is_memory": bool(parts) and parts[0] == ROOT,
        "is_org": len(parts) > 1 and parts[0] == ROOT and parts[1] == ORG_ID,
    }


def user_of(namespace: object) -> str | None:
    info = parse(namespace)
    if not info["is_memory"] or info["is_org"]:
        return None
    scope = info["scope"]
    return scope if isinstance(scope, str) and scope else None
