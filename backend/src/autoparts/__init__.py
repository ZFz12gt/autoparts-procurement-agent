"""汽车零部件智能采购助手（Auto Parts Procurement Agent）。

分层（依赖只能自上而下）：

    api / mcp          入站适配器：HTTP / MCP 协议
    agent              应用编排：Agent 装配、Harness、中间件、工具
    infrastructure     出站适配器：ERP HTTP、MongoDB、Docker 沙箱
    domain             纯领域：实体、不变量、端口 Protocol（零 IO、零框架）
    shared             横切工具：日志、异常、信封、分页
"""

__version__ = "0.1.0"

__all__ = ["__version__"]
