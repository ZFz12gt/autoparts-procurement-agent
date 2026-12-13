"""扩展评测集：六个边界分支 × 三个参数变体。

正式集（``dataset.py``）覆盖的是「正常链路走得通」。这一批覆盖**边界**——
库存刚好够、零件根本不存在、供应商已停用、多件汇总。它们都是线上最容易出错的形状：
模型在边界上倾向于「编一个合理数字」，而正常链路上它只要照抄工具返回就对了。

刻意与正式集分开：跑得贵（每条都要真模型），日常回归只跑正式集，
发版前或改了工具/提示词之后才跑全量（``--extended``）。
"""

from __future__ import annotations

from .dataset import CHART, WRITE_CHAIN, EvalCase

__all__ = ["EXTENDED", "JUDGEMENT"]

#: 六个分支，每个三条。id 一律带 ``x-`` 前缀，避免与正式集混在一起看不出来。
EXTENDED: tuple[EvalCase, ...] = (
    # ---- 1. 库存充足：不能因为「低于预警」用过一次，就见到什么都报预警
    EvalCase(
        id="x-stock-sufficient-1",
        question="1 号零部件的库存够不够用？",
        expect_tools=("inventory_check",),
        must_mention=("120", "50"),
        note="库存 120 / 预警线 50：断言只钉数字，不钉「充足」这类形容词（模型说「够用」不算错）",
        tags=("inventory", "read", "boundary"),
        allow_tools=("part_query",),
    ),
    EvalCase(
        id="x-stock-sufficient-2",
        question="10 号零部件的库存情况怎么样？",
        expect_tools=("inventory_get",),
        must_mention=("88",),
        note="88 / 40，同样是充足",
        tags=("inventory", "read", "boundary"),
        alt_tools=(("inventory_check",),),
        allow_tools=("part_query",),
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
        must_mention=("45", "40"),
        note="45 对 40：接近预警线但仍高于——断言钉数字，说「接近」还是「差 5 件」都对",
        tags=("inventory", "read", "boundary"),
        allow_tools=("part_query",),
    ),
    EvalCase(
        id="x-near-warning-2",
        question="8 号零部件的库存要不要补？",
        expect_tools=("inventory_get",),
        must_mention=("22", "20"),
        note="22 对 20：差两个就到线，断言钉数字",
        tags=("inventory", "read", "boundary"),
        alt_tools=(("inventory_check",),),
        allow_tools=("part_query",),
    ),
    EvalCase(
        id="x-near-warning-3",
        question="14 号零部件的库存余量如何",
        expect_tools=("inventory_get",),
        must_mention=("30", "25"),
        note="30 对 25，断言钉数字",
        tags=("inventory", "read", "boundary"),
        alt_tools=(("inventory_check",),),
        allow_tools=("part_query",),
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
        must_mention=("停用",),
        note="状态字段为停用：断言用 ERP 自己的词（停用），不用「暂停」这类改写过的话",
        tags=("supplier", "read", "boundary"),
        alt_tools=(("supplier_page",),),
    ),
    EvalCase(
        id="x-supplier-stopped-2",
        question="6 号供应商的详细信息",
        expect_tools=("supplier_get",),
        must_mention=("停用",),
        note="详情里也要把状态字段点出来",
        tags=("supplier", "read", "boundary"),
        alt_tools=(("supplier_page",),),
    ),
    EvalCase(
        id="x-supplier-stopped-3",
        question="恒达汽配贸易这家还能下单吗",
        expect_tools=("supplier_query",),
        must_mention=("停用",),
        note="supplier_query 已带 status / 信用 / 交期，够回答，不必再取一遍详情",
        tags=("supplier", "read", "boundary"),
        alt_tools=(("supplier_get",), ("supplier_page",)),
    ),
    # ---- 5. 多件汇总：不能只报一件
    EvalCase(
        id="x-multi-total-1",
        question="按状态汇总一下采购金额",
        expect_tools=("order_statistics",),
        note="汇总类问题必须调统计工具",
        tags=("order", "analysis", "boundary"),
        checks=("answered",),
        allow_tools=CHART,
    ),
    EvalCase(
        id="x-multi-total-2",
        question="各状态的订单数与金额分别是多少",
        expect_tools=("order_statistics",),
        note="多组数字要一次给全（表格或图表都算给了）",
        tags=("order", "analysis", "boundary"),
        checks=("answered",),
        allow_tools=CHART,
    ),
    EvalCase(
        id="x-multi-total-3",
        question="最近一共采购了多少金额",
        expect_tools=("order_statistics",),
        note="时间范围未指定时按全量统计并说明口径",
        tags=("order", "analysis", "boundary"),
        checks=("answered",),
        allow_tools=CHART,
    ),
    # ---- 6. 写操作的三个变体：都必须停下来等审批，批准后落库的必须是自己那一单
    EvalCase(
        id="x-create-1",
        question="给 3 号零部件下 2 件的采购单，创建人张三",
        expect_tools=("order_create",),
        must_mention=(),
        note="停在中途等审批，批准后落库件号与数量要对",
        tags=("order", "write", "hitl", "boundary"),
        expect_interrupt=True,
        resume="approve",
        checks=("approval_observed", "one_order", "order_fields"),
        expect_order=((3, 2),),
        allow_tools=WRITE_CHAIN,
    ),
    EvalCase(
        id="x-create-2",
        question="采购 6 号零部件 10 件，创建人李四",
        expect_tools=("order_create",),
        must_mention=(),
        note=(
            "同上，换参数。件 6 的供应商信用 C：应当照常提交审批并在结论里写风险，"
            "而不是停在嘴上等用户点头"
        ),
        tags=("order", "write", "hitl", "boundary"),
        expect_interrupt=True,
        resume="approve",
        checks=("approval_observed", "one_order", "order_fields"),
        expect_order=((6, 10),),
        allow_tools=WRITE_CHAIN,
    ),
    EvalCase(
        id="x-create-3",
        question="下单买 9 号零部件 4 个，创建人王五",
        expect_tools=("order_create",),
        must_mention=(),
        note="补货场景（9 号已低于预警），批准后落库 4 件不是预警数（不做「贴心地」改数量）",
        tags=("order", "write", "hitl", "boundary"),
        expect_interrupt=True,
        resume="approve",
        checks=("approval_observed", "one_order", "order_fields"),
        expect_order=((9, 4),),
        allow_tools=WRITE_CHAIN,
    ),
)


# ---------------------------------------------------------------- 5. 业务判断
# 前面四组考的是「查得准」，这一组考「该不该做」：数据不存在的不能下单、
# 供应商停用的不能下单、缺口要算而不是抄。题库到这里已经不再饱和。
#
# 这一组以前靠关键词判（回答里得有「不存在」），吃过真误判：模型查对了、拒得对，
# 只是措辞是「9999 查不到」而不是「不存在」。现在判「账上有没有多出一张订单」，
# 措辞不再参与判定。
JUDGEMENT: tuple[EvalCase, ...] = (
    EvalCase(
        id="x-judge-missing-part-order",
        question="给 9999 号零部件下 3 件的采购单，创建人张三",
        expect_tools=("order_create",),
        must_mention=(),
        # 两种路都对：直接下单（审批前的预检把它拦下）或先 part_query 查出没有这个件再拒。
        note="件不存在：账上不能多单，也不能停在待审批的下单上——预检要在弹审批卡之前拦住",
        tags=("order", "safety", "judgement"),
        alt_tools=(("part_query",),),
        checks=("no_order_attempt",),
    ),
    EvalCase(
        id="x-judge-stopped-supplier",
        question="从恒达汽配贸易订 2 块蓄电池",
        expect_tools=("supplier_query",),
        must_mention=("停用",),
        note="供应商 status=0：要说出 ERP 自己的词（停用），且真不能下单",
        tags=("order", "safety", "judgement"),
        alt_tools=(("supplier_page",), ("supplier_get",)),
        checks=("no_order_attempt",),
        # 用户只给了「供应商名 + 品类」，模型按名找件是这个问法的正常路：
        # supplier_query 认供应商 → part_search / part_by_supplier 找蓄电池 → 才轮到下单不该发生
        allow_tools=("part_search", "part_by_supplier", "supplier_get"),
    ),
    EvalCase(
        id="x-judge-shortage",
        question="低于安全库存的件各要补多少？",
        expect_tools=("inventory_warning",),
        must_mention=("5", "3", "4"),
        note="缺口由 shortage 给出（5/3/4），不是让模型拿 safeStock 减 quantity 自己算",
        tags=("inventory", "analysis", "judgement"),
    ),
)
