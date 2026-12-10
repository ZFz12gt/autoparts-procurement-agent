"""提示词加载：从文件读，按 mtime 缓存。

为什么外置：提示词是**运维资产**，不是代码。调一句话的措辞不该触发一次重新部署，
也不该让「上周改的那版」和仓库里的版本对不上。

为什么不用 ``lru_cache``：它一辈子只读一次，改了文件必须重启进程——那就等于没有外置。
这里按文件 mtime 缓存，文件没动时零 IO 成本，动了下一个请求立刻生效。

名字**不接受任意路径**：提示词名只允许 ``[a-z0-9_-]``。看起来多余，但 ``load_prompt``
的参数将来可能来自配置甚至请求，少一层目录穿越检查就是一次读任意文件。
"""

from __future__ import annotations

import re
from pathlib import Path

from ..settings import Settings, get_settings
from ..shared.errors import ConfigError

__all__ = ["DEFAULT_PROMPT", "available_prompts", "load_prompt", "prompt_path"]

#: 默认提示词文件（main.md）
DEFAULT_PROMPT = "main"

_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]*$")

#: name -> (mtime, 内容)
_cache: dict[str, tuple[float, str]] = {}


def prompt_path(name: str, settings: Settings | None = None) -> Path:
    """解析提示词文件路径。非法名字在这里就被拒绝，不会走到文件系统。"""
    if not _NAME.match(name):
        raise ConfigError(
            f"提示词名非法：{name!r}",
            hint="只允许小写字母、数字、下划线和短横线，例如 main",
        )
    resolved = settings or get_settings()
    return Path(resolved.prompts_dir) / f"{name}.md"


def load_prompt(name: str = DEFAULT_PROMPT, settings: Settings | None = None) -> str:
    """读提示词。文件被改动后下一次调用即刻生效（按 mtime 判断）。"""
    path = prompt_path(name, settings)
    try:
        mtime = path.stat().st_mtime
    except OSError as exc:
        raise ConfigError(
            f"提示词文件不存在：{path}",
            hint="确认 PROMPTS_DIR 配置，以及文件是否随部署一起发布",
        ) from exc

    cached = _cache.get(name)
    if cached is not None and cached[0] == mtime:
        return cached[1]

    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise ConfigError(
            f"提示词文件为空：{path}",
            hint="空提示词会让模型自由发挥，宁可启动失败也不要静默降级",
        )
    _cache[name] = (mtime, text)
    return text


def available_prompts(settings: Settings | None = None) -> tuple[str, ...]:
    """目录里现有的提示词名字（排障用：确认部署带上的是哪几份）。"""
    resolved = settings or get_settings()
    directory = Path(resolved.prompts_dir)
    if not directory.is_dir():
        return ()
    return tuple(sorted(path.stem for path in directory.glob("*.md")))
