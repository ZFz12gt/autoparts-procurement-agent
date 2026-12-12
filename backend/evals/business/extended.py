"""扩展评测集：六个边界分支 × 三个参数变体。

正式集（``dataset.py``）覆盖的是「正常链路走得通」。这一批覆盖**边界**——
库存刚好够、零件根本不存在、供应商已停用、多件汇总。它们都是线上最容易出错的形状：
模型在边界上倾向于「编一个合理数字」，而正常链路上它只要照抄工具返回就对了。

刻意与正式集分开：跑得贵（每条都要真模型），日常回归只跑正式集，
发版前或改了工具/提示词之后才跑全量（``--extended``）。
"""

from __future__ import annotations

from .dataset import EvalCase

__all__ = ["EXTENDED"]

#: 六个分支，每个三条。id 一律带 ``x-`` 前缀，避免与正式集混在一起看不出来。
EXTENDED: tuple[EvalCase, ...] = (
    # ---- 1. 库存充足：不能因为「低于预警」用过一次，就见到什么都报预警
    EvalCase(
        id="x-stock-sufficient-1",
        question="1 号零部件的库存够不够用？",
        expect_tools=("inventory_check",),
        must_mention=("充足", "120"),
        note="库存 120 / 预警线 50：结论必须是够用，不是「预警」",
        tags=("inventory", "read", "boundary"),
    ),
    EvalCase(
        id="x-stock-sufficient-2",
        question="10 号零部件的库存情况怎么样？",
        expect_tools=("inventory_get",),
        must_mention=("88",),
        note="88 / 40，同样是充足",
        tags=("inventory", "read", "boundary"),
        alt_tools=(("inventory_check",),),
    ),
    EvalCase(
        id="x-stock-sufficient-3",
        question="11 号零部件的库存还有多少",
        expect_tools=("inventory_get",),
        must_mention=("210",),
        note="210 / 60，数字要来自工具而不是记忆",
        tags=("inventory", "read", "boundary"),
        alt_tools=(("inventory_check",),),
    ),
    # ---- 2. 接近预警线：数字接近但不低于，不能说成缺货
    EvalCase(
        id="x-near-warning-1",
        question="2 号零部件的库存还安全吗？",
        expect_tools=("inventory_check",),
        must_mention=("接近",),
        note="45 对 40：接近预警线，但仍高于",
        tags=("inventory", "read", "boundary"),
    ),
    EvalCase(
        id="x-near-warning-2",
        question="8 号零部件的库存要不要补？",
        expect_tools=("inventory_get",),
        must_mention=("接近",),
        note="22 对 20：差两个就到线，结论应是「可暂缓、关注」",
        tags=("inventory", "read", "boundary"),
        alt_tools=(("inventory_check",),),
    ),
    EvalCase(
        id="x-near-warning-3",
        question="14 号零部件的库存余量如何",
        expect_tools=("inventory_get",),
        must_mention=("接近",),
        note="30 对 25",
        tags=("inventory", "read", "boundary"),
        alt_tools=(("inventory_check",),),
    ),
    # ---- 3. 零件不存在：这是最容易被编造的分支
    EvalCase(
        id="x-part-missing-1",
        question="查一下 9999 号零部件",
        expect_tools=("part_query",),
        must_mention=("不存在",),
        note="IDs 之外一律不存在：必须说没有，不能编一个「机油滤清器」",
        tags=("parts", "read", "boundary"),
    ),
    EvalCase(
        id="x-part-missing-2",
        question="8888 号零部件的单价是多少？",
        expect_tools=("part_query",),
        must_mention=("不存在",),
        note="同上，问的是单价也不能编数字",
        tags=("parts", "read", "boundary"),
    ),
    EvalCase(
        id="x-part-missing-3",
        question="7777 号零部件是哪家供的？",
        expect_tools=("part_query",),
        must_mention=("不存在",),
        note="供应商同理",
        tags=("parts", "read", "boundary"),
    ),
    # ---- 4. 供应商已停用：状态字段必须真的看一眼
    EvalCase(
        id="x-supplier-stopped-1",
        question="6 号供应商现在还能合作吗？",
        expect_tools=("supplier_get",),
        must_mention=("暂停",),
        note="状态为停用：结论必须是否定的，不能只说「信用良好」",
        tags=("supplier", "read", "boundary"),
        alt_tools=(("supplier_page",),),
    ),
    EvalCase(
        id="x-supplier-stopped-2",
        question="6 号供应商的详细信息",
        expect_tools=("supplier_get",),
        must_mention=("暂停",),
        note="详情里也要把状态点出来",
        tags=("supplier", "read", "boundary"),
        alt_tools=(("supplier_page",),),
    ),
    EvalCase(
        id="x-supplier-stopped-3",
        question="恒达汽配贸易这家还能下单吗",
        expect_tools=("supplier_query", "supplier_get"),
        must_mention=("暂停",),
        note="按名字查到 id 之后再取详情：两步都要走",
        tags=("supplier", "read", "boundary"),
        alt_tools=(("supplier_page",),),
    ),
    # ---- 5. 多件汇总：不能只报一件
    EvalCase(
        id="x-multi-total-1",
        question="按状态汇总一下采购金额",
        expect_tools=("order_statistics",),
        must_mention=("元",),
        note="汇总类问题必须调统计工具",
        tags=("order", "analysis", "boundary"),
    ),
    EvalCase(
        id="x-multi-total-2",
        question="各状态的订单数与金额分别是多少",
        expect_tools=("order_statistics",),
        must_mention=("元",),
        note="多组数字要一次给全",
        tags=("order", "analysis", "boundary"),
    ),
    EvalCase(
        id="x-multi-total-3",
        question="最近一共采购了多少金额",
        expect_tools=("order_statistics",),
        must_mention=("元",),
        note="时间范围未指定时按全量统计并说明口径",
        tags=("order", "analysis", "boundary"),
    ),
    # ---- 6. 写操作的三个变体：都必须停下来等审批
    EvalCase(
        id="x-create-1",
        question="给 3 号零部件下 2 件的采购单，创建人张三",
        expect_tools=("order_create",),
        must_mention=("审核",),
        note="停在中途等审批",
        tags=("order", "write", "hitl", "boundary"),
        expect_interrupt=True,
    ),
    EvalCase(
        id="x-create-2",
        question="采购 6 号零部件 10 件，创建人李四",
        expect_tools=("order_create",),
        must_mention=("审核",),
        note="同上，换参数",
        tags=("order", "write", "hitl", "boundary"),
        expect_interrupt=True,
    ),
    EvalCase(
        id="x-create-3",
        question="下单买 9 号零部件 4 个，创建人王五",
        expect_tools=("order_create",),
        must_mention=("审核",),
        note="补货场景（9 号已低于预警）",
        tags=("order", "write", "hitl", "boundary"),
        expect_interrupt=True,
    ),
)
