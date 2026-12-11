"""Mongo 索引：建不上不会报错，所以必须在这里盯住。

真实事故是这样来的：``MONGO_URI=mongodb://mongo:27017`` 不带库名，
``client.get_database()`` 抛 ``ConfigurationError``；而启动路径把这个异常降级成
warning（缺索引总比起不来好），于是**一条索引都没建，日志里只有一行 warning**。
线上表现是「越想越慢」，但没有任何报错。
"""

from __future__ import annotations

from typing import Any

from autoparts.infrastructure.mongo import (
    ARTIFACTS,
    MEMORIES,
    MongoStores,
    ensure_indexes,
)


class FakeCollection:
    def __init__(self, name: str) -> None:
        self.name = name
        self.indexes: list[Any] = []

    def create_index(self, keys: Any, **_kwargs: Any) -> None:
        self.indexes.append(keys)


class FakeDatabase:
    def __init__(self, name: str) -> None:
        self.name = name
        self.collections: dict[str, FakeCollection] = {}

    def __getitem__(self, name: str) -> FakeCollection:
        return self.collections.setdefault(name, FakeCollection(name))

    def __getattr__(self, name: str) -> FakeCollection:
        # pymongo 的 Database 支持 db.collection 这种属性写法，代码里两种都用
        if name.startswith("__"):
            raise AttributeError(name)
        return self[name]


class FakeClient:
    """故意**不实现** ``get_database()``：真实场景里 URI 不带库名时它就会抛。

    如果实现回退到 get_database()，这里会 AttributeError，测试直接失败。
    """

    def __init__(self) -> None:
        self.databases: dict[str, FakeDatabase] = {}

    def __getitem__(self, name: str) -> FakeDatabase:
        return self.databases.setdefault(name, FakeDatabase(name))


def stores(client: Any) -> MongoStores:
    return MongoStores(
        client=client,
        sessions=None,  # type: ignore[arg-type]  # 建索引用不到
        checkpointer=None,  # type: ignore[arg-type]
        db_name="autoparts",
    )


def test_uses_the_configured_database_not_the_uri_default() -> None:
    client = FakeClient()

    ensure_indexes(stores(client))

    assert list(client.databases) == ["autoparts"]


def test_creates_every_index_we_actually_query_with() -> None:
    client = FakeClient()

    ensure_indexes(stores(client))

    db = client["autoparts"]
    assert db["checkpoints"].indexes == [[("thread_id", 1)]]
    assert db[MEMORIES].indexes == [
        [("user_id", 1), ("text", 1)],
        [("user_id", 1), ("created_at", -1)],
    ]
    # 产物只按「我的、按时间排」查：列最近的和淘汰最旧的共用这一条
    assert db[ARTIFACTS].indexes == [[("owner", 1), ("created_at", 1), ("_id", 1)]]


def test_is_idempotent_so_it_can_run_on_every_start() -> None:
    client = FakeClient()

    ensure_indexes(stores(client))
    ensure_indexes(stores(client))

    # create_index 本身幂等；这里只保证没有「先删再建」之类会丢数据的花样
    assert len(client["autoparts"][ARTIFACTS].indexes) == 2
