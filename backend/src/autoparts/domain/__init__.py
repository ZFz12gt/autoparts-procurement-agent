"""纯领域层：实体、不变量、状态机与端口定义。

约束：不 import 任何框架（fastapi / langchain / pymongo / httpx / pydantic），
不发起 IO，不知道数据从哪个数据库或哪个 HTTP 接口来。
"""
