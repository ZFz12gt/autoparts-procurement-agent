"""产物库：两种实现行为要一致，否则「换 Mongo」就成了换语义。

这里最值钱的两个用例是淘汰与隔离：
- 淘汰算错一位，用户就会莫名少一份文件，或者库里无限长大；
- 隔离漏了，任何人调 ``list()`` 就能看到别人的报告。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from autoparts.agent.artifacts import (
    Artifact,
    InMemoryArtifactStore,
    MongoArtifactStore,
)
from autoparts.agent.request_scope import use_user
from autoparts.shared.errors import BusinessError, ParamError


class FakeCursor:
    """只实现本模块用到的两个动作：排序、迭代。"""

    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self._docs = docs

    def sort(self, keys: list[tuple[str, int]]) -> FakeCursor:
        for field, direction in reversed(keys):
            self._docs.sort(key=lambda doc: doc.get(field), reverse=direction < 0)
        return self

    def __iter__(self) -> Any:
        return iter(self._docs)


class FakeCollection:
    """够用的假集合。没有 mongomock 依赖，只实现被测代码真正会调的那几个方法。

    故意不做得更真：假集合越像 Mongo，测出来的就越是假集合像不像，不是代码对不对。
    """

    def __init__(self) -> None:
        self.docs: dict[str, dict[str, Any]] = {}

    def insert_one(self, doc: dict[str, Any]) -> None:
        self.docs[doc["_id"]] = dict(doc)

    def find_one(self, flt: dict[str, Any]) -> dict[str, Any] | None:
        for doc in self.docs.values():
            if self._match(doc, flt):
                return doc
        return None

    def find(
        self, flt: dict[str, Any], projection: dict[str, int] | None = None
    ) -> FakeCursor:
        found = []
        for doc in self.docs.values():
            if not self._match(doc, flt):
                continue
            if projection is not None:
                doc = {key: doc[key] for key in doc if projection.get(key) != 0}
            found.append(doc)
        return FakeCursor(found)

    def delete_many(self, flt: dict[str, Any]) -> None:
        doomed = [key for key, doc in self.docs.items() if self._match(doc, flt)]
        for key in doomed:
            del self.docs[key]

    @staticmethod
    def _match(doc: dict[str, Any], flt: dict[str, Any]) -> bool:
        for field, want in flt.items():
            if isinstance(want, dict) and "$in" in want:
                if doc.get(field) not in want["$in"]:
                    return False
            elif doc.get(field) != want:
                return False
        return True


def memory_store() -> Any:
    return InMemoryArtifactStore()


def mongo_store() -> Any:
    return MongoArtifactStore(FakeCollection())


@pytest.fixture(params=[memory_store, mongo_store], ids=["memory", "mongo"])
def store(request: pytest.FixtureRequest) -> Any:
    return request.param()


@pytest.fixture(params=[memory_store, mongo_store], ids=["memory", "mongo"])
def make_store(request: pytest.FixtureRequest) -> Callable[[int], Any]:
    """同一套行为测试跑两边：构造一个限量的库。"""

    def build(max_items: int) -> Any:
        if request.param is mongo_store:
            return MongoArtifactStore(FakeCollection(), max_items=max_items)
        return InMemoryArtifactStore(max_items=max_items)

    return build


def test_put_then_get_returns_the_same_bytes(store: Any) -> None:
    artifact = store.put("报价单.md", "text/markdown", "内容".encode())

    assert store.get(artifact.id).content == "内容".encode()
    assert artifact.to_payload()["filename"] == "报价单.md"


def test_list_is_oldest_first(store: Any) -> None:
    """路由靠 reversed() 把它翻成「新的在前」，顺序错了历史记录就倒着长。"""
    first = store.put("a.txt", "text/plain", b"1")
    second = store.put("b.txt", "text/plain", b"2")

    assert [item.id for item in store.list()] == [first.id, second.id]


def test_missing_artifact_is_a_business_error(store: Any) -> None:
    with pytest.raises(BusinessError):
        store.get("nope")


def test_another_users_artifact_is_not_reachable(store: Any) -> None:
    """产物是「这个人生成的文件」。漏了这条，任何人 list 一下就看到别人的报告。"""
    with use_user("alice"):
        mine = store.put("a.txt", "text/plain", b"alice")

    with use_user("bob"):
        assert store.list() == []
        with pytest.raises(BusinessError):
            store.get(mine.id)


def test_keeps_only_the_newest_n(make_store: Callable[[int], Any]) -> None:
    store = make_store(3)
    for index in range(6):
        store.put(f"{index}.txt", "text/plain", b"x")

    assert [item.filename for item in store.list()] == ["3.txt", "4.txt", "5.txt"]


def test_eviction_is_per_user(make_store: Callable[[int], Any]) -> None:
    """一个用户刷屏不该把别人的文件删掉。"""
    store = make_store(2)

    with use_user("quiet"):
        kept = store.put("keep.txt", "text/plain", b"keep")
    with use_user("noisy"):
        for index in range(5):
            store.put(f"{index}.txt", "text/plain", b"x")

    with use_user("quiet"):
        assert [item.id for item in store.list()] == [kept.id]
    with use_user("noisy"):
        assert len(store.list()) == 2


def test_empty_and_oversized_content_are_rejected(store: Any) -> None:
    """两个实现共用一份校验：一边收一边不收，就是一边能传 2MB 一边报错。"""
    with pytest.raises(ParamError):
        store.put("empty.txt", "text/plain", b"")
    with pytest.raises(ParamError):
        store.put("huge.txt", "text/plain", b"x" * 1_000_001)


def test_list_does_not_load_the_file_content() -> None:
    """50 份 × 1MB 全读回来只为显示文件名，是白花的内存。"""
    store = MongoArtifactStore(FakeCollection())
    store.put("a.bin", "application/octet-stream", b"x" * 1000)

    listed = store.list()[0]

    assert listed.content == b""
    assert listed.size == 1000  # 大小得单独存，不能从空的 content 推


def test_mongo_store_survives_a_new_instance() -> None:
    """这条就是「做 2c」的理由：重启之后下载链接还得能用。"""
    collection = FakeCollection()
    artifact = MongoArtifactStore(collection).put("报告.md", "text/markdown", b"hi")

    reborn = MongoArtifactStore(collection)  # 新进程，同一张表

    assert reborn.get(artifact.id).content == b"hi"


def test_dataclass_defaults_keep_old_construction_working() -> None:
    """别的模块直接 Artifact(...) 构造时不该被迫传新字段。"""
    item = Artifact(id="x", filename="a", media_type="text/plain", content=b"123")

    assert item.size == 3
    assert item.owner == ""
