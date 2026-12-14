"""记忆数据集，两套标注。

1. ``RecallCase`` / ``MEMORIES``：读——一条记忆 + 一个该召回它的提问。
   挑的都是真实会说出口的话：用户不会用「库存补货策略」这种书面语提问，
   而会说「缺货了该补多少」——召回靠的是字面重叠，数据集就必须按口语写。
2. ``WriteCase`` / ``WRITE_CASES``：写——一句用户原话 + 该抽出来的偏好。
   只标注「四个稳定偏好 + 最近供应商」这些规则声称覆盖的维度；
   ``recent_queries`` 是流水不是偏好，不计分。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RecallCase:
    query: str
    expected: str


#: 记忆库。顺序无意义，但每条都必须能被至少一个提问召回，否则就是死记忆。
MEMORIES: tuple[str, ...] = (
    "下单默认现结，不要账期",
    "优先用曼牌滤芯",
    "供应商 4 号不要再用了",
    "采购单创建人是张三",
    "库存安全线按 30 天用量算",
    "报表要按状态分组",
    "报价超过 5000 元要先问我在哪家买",
    "刹车片只从博世或泰明顿进货",
)


CASES: tuple[RecallCase, ...] = (
    RecallCase("下单要不要账期", "下单默认现结，不要账期"),
    RecallCase("滤芯选哪个牌子", "优先用曼牌滤芯"),
    RecallCase("4 号供应商还能合作吗", "供应商 4 号不要再用了"),
    RecallCase("采购单创建人写谁", "采购单创建人是张三"),
    RecallCase("安全库存按多少天算", "库存安全线按 30 天用量算"),
    RecallCase("报表怎么分组", "报表要按状态分组"),
    RecallCase("五千以上的报价怎么处理", "报价超过 5000 元要先问我在哪家买"),
    RecallCase("刹车片从哪家进", "刹车片只从博世或泰明顿进货"),
    RecallCase("账期的事", "下单默认现结，不要账期"),
    RecallCase("曼牌还是别的牌子", "优先用曼牌滤芯"),
    # ---- 以下是**故意留的硬例**：口语改写后与记忆没有字面重叠（同义词典也救不回）。
    # 它们的作用不是「凑及格率」，而是把「换个说法就召回不到」这个已知代价钉在报告里。
    RecallCase("付款方式一般怎么定", "下单默认现结，不要账期"),
    # 「制动件」靠同义词典能救回，留着当那张词表的回归用例。
    RecallCase("制动件从哪家进", "刹车片只从博世或泰明顿进货"),
)


# ---------------------------------------------------------------- 写侧

#: 计分的偏好字段。``recent_queries`` 不进：它每轮都写，等于流水。
TRACKED_FIELDS: tuple[str, ...] = (
    "preferred_chart_type",
    "preferred_output",
    "preferred_currency",
    "preferred_language",
    "recent_suppliers",
)


@dataclass(frozen=True, slots=True)
class WriteCase:
    """一句用户原话，以及「该被规则抽成什么」。

    ``expect`` 为空表示**不该写任何偏好**——那些就是污染检查：一时的语境
    （这批货/这次）、否定句（别给我图表）、反问句都不该变成长期偏好。
    """

    text: str
    expect: dict[str, str]
    #: 模拟同一轮里的工具调用参数 (arg_key, value)，用于验「实体优先取参数」。
    tool_args: tuple[tuple[str, str], ...] = ()
    note: str = ""


WRITE_CASES: tuple[WriteCase, ...] = (
    # ---- 该记：明确的长期偏好 ----
    WriteCase("以后报表都用柱状图", {"preferred_chart_type": "bar"}, note="长期信号词"),
    WriteCase("报价单一律输出 markdown", {"preferred_output": "markdown"}),
    WriteCase("金额统一按美元计价", {"preferred_currency": "USD"}),
    WriteCase("以后都用英文回我", {"preferred_language": "en"}),
    WriteCase("默认给我表格，不要长篇", {"preferred_output": "table"}),
    WriteCase("图表改成折线图", {"preferred_chart_type": "line"}, note="覆盖旧偏好"),
    WriteCase("以后结算都用人民币", {"preferred_currency": "CNY"}),
    WriteCase("以后零件查询结果都用表格展示", {"preferred_output": "table"}),
    WriteCase("记住：我只看 JSON", {"preferred_output": "json"}, note="显式「记住」"),
    WriteCase("以后不说中文了，全英文", {"preferred_language": "en"}, note="后一句覆盖前一句"),
    WriteCase(
        "查一下博世最近三个月的报价",
        {"recent_suppliers": "博世"},
        tool_args=(("supplier_name", "博世"),),
        note="实体优先取工具参数",
    ),
    WriteCase("以后都从泰明顿公司进货", {"recent_suppliers": "泰明顿"}, note="正则兜底抽名"),
    WriteCase(
        "以后都用 bar chart 展示",
        {"preferred_chart_type": "bar"},
        note="中英混排：词表有英文别名，大小写无关",
    ),
    # ---- 不该记：一次性语境 / 否定 / 反问 ----
    WriteCase("这次先出个饼图看看", {}, note="本次语境不写偏好"),
    WriteCase("不要用饼图", {}, note="否定句"),
    WriteCase("这批货计价用美元", {}, note="批内语境：不该变长期货币偏好"),
    WriteCase("上次那张表用的是什么格式", {}, note="反问历史，不是偏好"),
    WriteCase("把库存预警导成饼状图了吗", {}, note="询问是否已做"),
    WriteCase("临时用英文截个图就行", {}, note="临时语境"),
    WriteCase(
        "以后别给我图表，我要纯文字",
        {"preferred_output": "text"},
        note="否定变体：前半句的「图表」不能记，后半句的「纯文字」要记",
    ),
    WriteCase("供应商 4 号以后不要再用了", {}, note="业务事实，不是输出偏好"),
    # ---- 已知漏记：留着挂可见，不靠它凑数 ----
    WriteCase(
        "以后图表要圆的那种", {"preferred_chart_type": "donut"}, note="描述式说法，关键词表盖不住"
    ),
)
