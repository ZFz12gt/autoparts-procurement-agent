"""流式对话路由：``POST /api/chat`` 与审批恢复 ``POST /api/chat/approval``，都是 SSE。

一个回合里发生的事：
1. 取会话（没给 sessionId 就新建）；
2. 把历史消息 + 这次提问交给 Agent，边跑边把 token / 工具调用 / 阶段推给前端；
3. 需要评审时判一次，打回就带着评审意见再跑一遍（最多 max_iterations 次）。请求里带了
   ``review_rubric`` 时改用它做验收标准，并且**必定评审**：调用方给了标准就是在要一个判定，
   再让路由说「这问题不值得审」等于把标准默默丢了；
4. 写工具要审批：流停在 ``approval`` 事件上等人点，点完用 approval 接口继续同一回合；
5. 结束后把「用户提问 + 最终回答」写回会话。

第 5 步只存这两条：中间的 AIMessage(tool_calls)、ToolMessage、评审意见都是实现细节，
存下来会让历史越来越长、把上下文预算吃光，而且下一次对话模型并不需要重看这些。

打回重跑是**整轮重来**，不是「只重写最后一段」：重跑时模型能看到前一次的回答和评审
意见，但工具会被再调一遍。之所以接受这个代价，是因为省事的做法（把草稿塞回同一个图）
会让图和对话历史的对应关系变得模糊，出问题时很难解释「这个答案是哪一轮的产物」。

审批走中断（interrupt）而不是「先执行再撤销」：写操作没有撤销语义，只能先停下来问。
代价是这个回合必须存在 checkpointer 里（thread_id = sessionId），恢复时从断点继续。
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Awaitable, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from langgraph.types import Command
from pydantic import BaseModel, Field, StringConstraints

from ...agent.harness.approval import is_write_tool
from ...agent.harness.limits import escalate
from ...agent.harness.review_gate import Verdict
from ...agent.harness.router import route_async
from ...agent.harness.tool_errors import track_failures
from ...agent.request_scope import use_user
from ...agent.subagents import DELEGATE_TOOL
from ...agent.tracing import ToolSpan, TraceRecorder
from ...sessions import DisplayMessage, DisplayToolCall
from ...shared.errors import AccessError, AppError, BusinessError, InfrastructureError
from ...shared.log import get_logger
from ..context import AppContext, AppContextDep
from ..sse import (
    _read_status,
    approval_event,
    done_event,
    error_event,
    interrupt_event,
    phase_event,
    review_event,
    start_event,
    thinking_event,
    todo_event,
    token_event,
    tool_args_event,
    tool_end_event,
    tool_result_event,
    tool_start_event,
)

__all__ = ["router"]

logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["chat"])

#: SSE 必须禁掉的中间层行为：nginx 默认缓冲会让「流式」变成「一次性返回」。
STREAM_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

#: 历史卡片里参数/结果的摘要上限。全文在 trace 与日志里，不进会话文档。
_CARD_LIMIT = 300
#: 一轮最多几张卡片。异常循环会把工具调几百次，历史不能跟着无限长。
_MAX_CARDS = 40


class ChatRequest(BaseModel):
    message: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)
    ] = Field(description="用户这次说的话")
    session_id: str | None = Field(default=None, description="续聊时带上；新会话留空")
    user_id: str = Field(default="", max_length=64, description="会话归属；留空表示不区分用户")
    username: str = Field(default="", max_length=64, description="展示用的用户名")
    review_rubric: str | None = Field(
        default=None,
        max_length=2000,
        description="调用方自带的验收标准：给了就用它评审，且与本轮路由结论无关",
    )


class ApprovalVote(BaseModel):
    session_id: str = Field(description="等待审批的会话")
    approval_id: str = Field(description="approval 事件里给的 approvalId")
    decision: Literal["approve", "reject", "edit"] = Field(
        description="批准 / 拒绝 / 改参数后再执行"
    )
    #: ``decision=edit`` 时的新参数（整份替换，不是增量）。
    #: 只有 ``edit`` 用得上，其它决策传了也忽略。
    arguments: dict[str, Any] | None = Field(
        default=None, description="decision=edit 时的新参数，整份替换 tool_args"
    )
    #: 会话归属。带上的话会与库里记录的 owner 比对，不同就 403。
    user_id: str = Field(default="", max_length=64, description="会话归属，用于越权校验")


class ResumeVote(BaseModel):
    """通用恢复：把 ``data`` 原样交回中断点。

    审批能用 ``approval`` 接口（语义清楚、前端好写），但「补订单字段」这种中断的
    恢复值是一组字段，不是 approve/reject。给它开一个新接口比把 ``decision``
    扩成一个任意结构要好：审批的本地校验（approvalId 必须匹配）不能因为多了一种
    中断而变松。
    """

    session_id: str = Field(description="停在中断上的会话")
    approval_id: str = Field(description="中断事件里给的 approvalId")
    data: dict[str, Any] = Field(description="回给中断点的数据，形状由中断的 kind 决定")
    user_id: str = Field(default="", max_length=64, description="会话归属，用于越权校验")


@router.post("/chat")
async def chat(payload: ChatRequest, context: AppContextDep) -> StreamingResponse:
    """跑一个回合，以 SSE 返回。错误也在流里（流开始后改不了状态码）。"""
    session = await context.store.aget(payload.session_id) if payload.session_id else None
    if payload.session_id and session is None:
        raise BusinessError(
            f"会话 {payload.session_id} 不存在",
            hint="会话可能已过期；不带 sessionId 重新开一个",
        )
    if session is not None:
        _check_owner(session.user_id, payload.user_id)
    current = session or await context.store.acreate(
        user_id=payload.user_id, username=payload.username
    )
    if await _pending_of(context, current.id) is not None:
        raise BusinessError(
            "上一轮操作还在等待审批",
            hint="先调用 POST /api/chat/approval 批准或拒绝，再继续对话",
        )
    # 历史不在这里读：它必须和「写回历史」在同一个临界区里，
    # 否则并发两轮里后一轮拿到的是前一轮还没写回去的旧快照。
    return StreamingResponse(
        _turn(
            context,
            current.id,
            payload.message.strip(),
            user_id=current.user_id,
            rubric=payload.review_rubric,
        ),
        media_type="text/event-stream",
        headers=STREAM_HEADERS,
    )


def _check_owner(owner: str, caller: str) -> None:
    """会话归属。两边都非空时才比——不区分用户是本项目的合法部署方式（演示、单机）。

    为什么必须校验：只要知道 sessionId 就能续聊，等于把别人的对话历史（含审批卡片）
    连同沙箱工作区一起交出去。
    """
    if owner and caller and owner != caller:
        raise AccessError(
            "该会话不属于当前用户",
            hint="从自己的历史列表重新打开，或不带 user_id 使用单用户模式",
        )


@router.get("/chat/{session_id}/state")
async def turn_state(session_id: str, context: AppContextDep, user_id: str = "") -> dict[str, Any]:
    """这一轮是不是停在等审批。

    前端刷新页面后要能恢复「有一张审批卡在等我」的状态：只靠内存里的 SSE 流做不到，
    流已经断了。所以给一个显式的查询口，返回中断详情（没有就 null）。
    """
    session = await context.store.aget(session_id)
    if session is None:
        raise BusinessError(f"会话 {session_id} 不存在", hint="会话可能已过期；从历史列表重新打开")
    _check_owner(session.user_id, user_id)
    pending = await _pending_of(context, session_id)
    return {
        "sessionId": session_id,
        "interrupted": pending is not None,
        "pending": pending,
        # 刷新后评审结论也能读到：它和图里那份 review_result 是同一份
        "review": await _review_of(context, session_id),
    }


@router.post("/chat/approval")
async def approval(payload: ApprovalVote, context: AppContextDep) -> StreamingResponse:
    """批准/拒绝后继续同一回合。校验 approvalId，防止重复提交或旧页面误批。"""
    session = await context.store.aget(payload.session_id)
    if session is None:
        raise BusinessError(
            f"会话 {payload.session_id} 不存在", hint="重新发起一次对话；审批状态不会跨会话保留"
        )
    _check_owner(session.user_id, payload.user_id)
    pending = await _pending_of(context, payload.session_id)
    if pending is None:
        raise BusinessError(
            "当前没有等待审批的操作",
            hint="可能已经处理过，或会话已重开；发新消息即可继续",
        )
    if pending["approvalId"] != payload.approval_id:
        raise BusinessError(
            "审批编号不匹配",
            hint="页面上可能是过期的审批卡；用最新的一帧 approval 事件里的 approvalId",
        )
    return StreamingResponse(
        _resume(
            context,
            payload.session_id,
            payload.decision,
            arguments=payload.arguments,
            user_id=session.user_id,
        ),
        media_type="text/event-stream",
        headers=STREAM_HEADERS,
    )


@router.post("/chat/resume")
async def resume(payload: ResumeVote, context: AppContextDep) -> StreamingResponse:
    """把任意数据交回中断点（补字段、表单等非审批中断用）。

    与 ``/chat/approval`` 一样校验 approvalId：没有它，一个旧页面就能往一个已经
    恢复过的回合里再塞一次数据，模型会以为用户又答了一遍。
    """
    session = await context.store.aget(payload.session_id)
    if session is None:
        raise BusinessError(
            f"会话 {payload.session_id} 不存在", hint="重新发起一次对话；中断状态不会跨会话保留"
        )
    _check_owner(session.user_id, payload.user_id)
    pending = await _pending_of(context, payload.session_id)
    if pending is None:
        raise BusinessError(
            "当前没有等待补充的操作",
            hint="可能已经处理过；发新消息即可继续",
        )
    if pending["approvalId"] != payload.approval_id:
        raise BusinessError(
            "中断编号不匹配",
            hint="用最新的一帧事件里的 approvalId，不要用页面缓存里的",
        )
    return StreamingResponse(
        _resume_data(context, payload.session_id, payload.data, user_id=session.user_id),
        media_type="text/event-stream",
        headers=STREAM_HEADERS,
    )


class TurnState:
    """一次流式执行的产出。用可变对象收集，免得生成器返回值到处传。"""

    __slots__ = ("answer", "cards", "pending", "tool_calls")

    def __init__(self) -> None:
        self.answer = ""
        self.tool_calls = 0
        self.pending: dict[str, Any] | None = None
        #: 历史里的工具卡片（与 trace 分开：这里只留给人看的摘要）
        self.cards: list[dict[str, str]] = []


@dataclass(frozen=True, slots=True)
class _Frames:
    """一个图事件要发出去的一批帧。``tool_call`` 表示这算一次工具调用。"""

    frames: tuple[str, ...]
    tool_call: bool = False


async def _turn(
    context: AppContext,
    session_id: str,
    message: str,
    *,
    user_id: str | None = None,
    rubric: str | None = None,
) -> AsyncIterator[str]:
    # 沙箱按用户分桶，工具只读 ContextVar——模型改不了自己的身份
    with use_user(user_id):
        # 同一用户一次只跑一轮：临界区包含「读历史」和「写回历史」，
        # 否则并发两轮里后一轮拿到的是前一轮还没写回去的旧历史。
        async with context.turn_locks.hold(user_id):
            async for frame in _turn_locked(context, session_id, message, rubric=rubric):
                yield frame


async def _turn_locked(
    context: AppContext,
    session_id: str,
    message: str,
    *,
    rubric: str | None = None,
) -> AsyncIterator[str]:
    """回合主体。历史在**持锁之后**才读，这是互斥的一半意义所在。"""
    session = await context.store.aget(session_id)
    history: list[Any] = list(session.messages) if session is not None else []
    yield start_event(session_id)
    # 排队期间上一轮可能停在了审批上：路由层已经拦过一次，但那次可能早于前一轮落库。
    # 这时响应头已发出去，改不了状态码，只能给一帧 error。
    if await _pending_of(context, session_id) is not None:
        yield error_event(
            BusinessError(
                "上一轮操作还在等待审批",
                hint="先调用 POST /api/chat/approval 批准或拒绝，再继续对话",
            )
        )
        return
    decision = await route_async(
        message, context.harness, context.classifier, context=_route_context(history)
    )
    standard = (rubric or "").strip() or None
    # 历史只用于路由与本轮上下文，不能再叠加到已有 checkpoint 上：存储里重建出来的
    # 消息没有 id，add_messages 无法去重，每轮会把整份历史再追加一遍（第 N 轮约 N² 条）。
    # 先清空再整份写入，state 才是「历史 + 本轮」。
    messages: list[Any] = [
        RemoveMessage(id=REMOVE_ALL_MESSAGES),
        *history,
        HumanMessage(message),
    ]
    turn = TurnState()
    trace = TraceRecorder(session_id=session_id, question=message)
    trace.routed(
        source=decision.source,
        task_type=decision.task_type.value,
        review=decision.should_review or standard is not None,
    )
    attempt = 0
    #: 本轮最后一次评审结论。循环会在多个点 break，统一在循环外写回状态，
    #: 少一处漏写就是一个「刷新后看不到评审结果」的 bug。
    review: dict[str, Any] | None = None

    try:
        while True:
            attempt += 1
            initial: dict[str, Any] = {
                "messages": messages,
                # 路由（可能问过模型分类器）的结论交给图：中间件不再自己重判一遍，
                # 否则「阶段=已完成」和「正在评审」会同时成立。
                "will_review": decision.should_review or standard is not None,
                # 同一个结论也交给中间件填「本轮任务类型」，两边永远一致
                "route_decision": {
                    "task_type": decision.task_type.value,
                    "reason": decision.reason,
                    "source": decision.source,
                    "review": decision.should_review or standard is not None,
                },
                # 新的一轮从「没有评审结论」开始：不清就会把上一轮的结论读成这一轮的
                "review_result": None,
            }
            if attempt > 1:
                # 打回重跑是**新的一次图执行**，状态从零开始。显式把阶段起点置为
                # 「规划中」，否则前两个阶段事件会重新发一遍，进度条看起来像倒退。
                initial["phase"] = "planning"
            async for frame in _stream(context, session_id, initial, turn, trace):
                yield frame

            if turn.pending is not None:
                # 审批前先把提问落库：答案要等用户点完才有，但问题已经发生了。
                # 已经跑过的工具也一并存下来——否则历史里只剩恢复后的那几个工具。
                await context.store.aappend(
                    session_id,
                    [HumanMessage(message)],
                    display=[
                        DisplayMessage(role="user", content=message),
                        DisplayMessage(role="assistant", content="", tool_calls=_cards_of(turn)),
                    ],
                )
                await _save_trace(context, trace, status="approval")
                yield _pending_frame(turn.pending)
                return
            if not turn.answer:
                await _save_trace(context, trace, status="no_answer")
                yield _no_answer()
                return
            reviewer = context.reviewer
            # 路由只在开场判一次；执行过程中可能出现它看不见的风险（写操作、工具失败、
            # 跨数据源、委派）。所以执行结束再按工具记录升级一次。
            escalation = escalate(
                [span.name for span in trace.tools],
                errors=sum(1 for span in trace.tools if not span.ok),
            )
            if reviewer is None:
                break
            if attempt > context.harness.review.max_iterations:
                # 到了上限：必须发一个结论出去，否则用户只看到答案、不知道为什么不重试了
                reason = f"评审重试次数已用完（{context.harness.review.max_iterations} 次）"
                trace.reviewed(Verdict.MAX_ITERATIONS_REACHED.value, attempt - 1, reason)
                review = {
                    "verdict": Verdict.MAX_ITERATIONS_REACHED.value,
                    "reason": reason,
                    "attempt": attempt - 1,
                    "criteria": [],
                }
                yield review_event(Verdict.MAX_ITERATIONS_REACHED.value, reason, attempt - 1, [])
                break
            if not decision.should_review and not escalation.needed and standard is None:
                break
            if not decision.should_review and standard is None:
                # 升级评审不写 state 的阶段：图已经走到 result，补一帧会变成
                # 「已完成 → 审查中」。只记 trace，用户仍会收到 review 事件。
                trace.phase("reviewing")

            outcome = await reviewer.evaluate(
                question=message,
                answer=turn.answer,
                task_type=decision.task_type,
                tool_names=[span.name for span in trace.tools],
                rubric=standard,
            )
            trace.reviewed(outcome.verdict.value, attempt, outcome.reason)
            review = {
                "verdict": outcome.verdict.value,
                "reason": outcome.reason,
                "attempt": attempt,
                "criteria": list(outcome.criteria),
                "by": outcome.by,
            }
            yield review_event(
                outcome.verdict.value, outcome.reason, attempt, list(outcome.criteria)
            )
            if outcome.passed:
                break
            if _not_replayable(trace):
                # 这一轮已经产生了「重跑一遍会重复劳动」的副作用：
                # - 写操作已落库，重跑会把 order_create / inventory_outbound 再执行一次
                #   （审批只拦得住第一次：重跑时参数已经不是模型新生成的）；
                # - 委派过子 Agent，子图的工具记录不会完整回到主图，看不出来它做过什么，
                #   重放等于把整段分析再做一遍。
                # 这类回合只评审一次，结论作为提醒交给用户，不再重跑。
                logger.warning(
                    "评审未通过但本轮已写库或已委派，不再重跑：%s（%s）",
                    outcome.reason,
                    [span.name for span in trace.tools if _replay_unsafe(span)],
                )
                break
            # 带着评审意见重跑：把上一轮的回答留在历史里，模型才知道要改什么
            messages = [
                *messages,
                AIMessage(content=turn.answer),
                HumanMessage(content=f"评审意见：{outcome.reason}\n请据此修正后重新作答。"),
            ]
    except AppError as exc:
        logger.warning("chat failed: %s", exc)
        await _save_trace(context, trace, status="error", error=exc.message)
        yield error_event(exc)
        return
    except Exception as exc:  # 边界：流里的异常只能变成一帧，不能变成 500
        logger.exception("chat crashed: %s", exc)
        await _save_trace(context, trace, status="error", error=str(exc))
        yield _crashed()
        return

    await _save_review(context, session_id, review)
    await _persist(
        context.store.aappend(
            session_id,
            [HumanMessage(message), AIMessage(turn.answer)],
            display=[
                DisplayMessage(role="user", content=message),
                DisplayMessage(role="assistant", content=turn.answer, tool_calls=_cards_of(turn)),
            ],
        ),
        what="本轮对话",
    )
    await _persist(_save_trace(context, trace, status="done"), what="trace")
    yield done_event(session_id, turn.answer, turn.tool_calls)


async def _resume(
    context: AppContext,
    session_id: str,
    decision: str,
    *,
    arguments: dict[str, Any] | None = None,
    user_id: str | None = None,
) -> AsyncIterator[str]:
    """从断点继续。恢复后**不再评审**：这一轮的主体已经在审批前跑完了，
    再打回会变成「批了又重做」，与用户的确认动作冲突。"""
    with use_user(user_id):
        # 恢复也在同一个临界区里：它继续的是同一轮的图执行，不能和新的回合并发
        async with context.turn_locks.hold(user_id):
            async for frame in _resume_locked(context, session_id, decision, arguments):
                yield frame


async def _resume_locked(
    context: AppContext,
    session_id: str,
    decision: str,
    arguments: dict[str, Any] | None = None,
) -> AsyncIterator[str]:
    yield start_event(session_id)
    turn = TurnState()
    trace = TraceRecorder(session_id=session_id, question=f"[审批恢复：{decision}]")
    # 恢复轮不走路由：是人在点按钮，不是模型判任务类型。但 trace 里必须留一笔，
    # 否则「这条回合为什么没走过路由」在汇总里看起来像丢数据。
    trace.routed(source="explicit", task_type="approval", review=False)
    # 中断的恢复值原样回给 ``interrupt()``：approve/reject 就是一个字符串，
    # edit 要带上人的新参数，ApprovalMiddleware 才接得住。
    resume: Any = (
        {"decision": "edit", "arguments": arguments or {}} if decision == "edit" else decision
    )
    try:
        async for frame in _stream(context, session_id, Command(resume=resume), turn, trace):
            yield frame
        if turn.pending is not None:  # 一回合里有第二个写工具
            await _save_trace(context, trace, status="approval")
            yield _pending_frame(turn.pending)
            return
        if not turn.answer:
            await _save_trace(context, trace, status="no_answer")
            yield _no_answer()
            return
    except AppError as exc:
        logger.warning("approval resume failed: %s", exc)
        await _save_trace(context, trace, status="error", error=exc.message)
        yield error_event(exc)
        return
    except Exception as exc:  # 边界：同上
        logger.exception("approval resume crashed: %s", exc)
        await _save_trace(context, trace, status="error", error=str(exc))
        yield _crashed()
        return

    await _persist(
        context.store.aappend(
            session_id,
            [AIMessage(turn.answer)],
            display=[
                DisplayMessage(role="assistant", content=turn.answer, tool_calls=_cards_of(turn))
            ],
        ),
        what="审批恢复的对话",
    )
    await _persist(_save_trace(context, trace, status="done"), what="trace")
    yield done_event(session_id, turn.answer, turn.tool_calls)


async def _resume_data(
    context: AppContext,
    session_id: str,
    data: dict[str, Any],
    *,
    user_id: str | None = None,
) -> AsyncIterator[str]:
    """把任意数据交回中断点。与 ``_resume`` 的区别只在恢复值：这里是一个 dict。

    恢复后同样**不再评审**：用户刚亲手填过字段，再打回重做等于说他填错了。
    """
    with use_user(user_id):
        async with context.turn_locks.hold(user_id):
            async for frame in _resume_data_locked(context, session_id, data):
                yield frame


async def _resume_data_locked(
    context: AppContext, session_id: str, data: dict[str, Any]
) -> AsyncIterator[str]:
    yield start_event(session_id)
    turn = TurnState()
    trace = TraceRecorder(session_id=session_id, question="[补充信息]")
    trace.routed(source="explicit", task_type="interrupt", review=False)
    try:
        async for frame in _stream(context, session_id, Command(resume=data), turn, trace):
            yield frame
        if turn.pending is not None:  # 补完一轮还缺：继续停在中断上
            await _save_trace(context, trace, status="approval")
            yield _pending_frame(turn.pending)
            return
        if not turn.answer:
            await _save_trace(context, trace, status="no_answer")
            yield _no_answer()
            return
    except AppError as exc:
        logger.warning("interrupt resume failed: %s", exc)
        await _save_trace(context, trace, status="error", error=exc.message)
        yield error_event(exc)
        return
    except Exception as exc:  # 边界：同上
        logger.exception("interrupt resume crashed: %s", exc)
        await _save_trace(context, trace, status="error", error=str(exc))
        yield _crashed()
        return

    await _persist(
        context.store.aappend(
            session_id,
            [AIMessage(turn.answer)],
            display=[
                DisplayMessage(role="assistant", content=turn.answer, tool_calls=_cards_of(turn))
            ],
        ),
        what="补充信息后的对话",
    )
    await _persist(_save_trace(context, trace, status="done"), what="trace")
    yield done_event(session_id, turn.answer, turn.tool_calls)


async def _stream(
    context: AppContext,
    session_id: str,
    payload: Any,
    turn: TurnState,
    trace: TraceRecorder,
) -> AsyncIterator[str]:
    """把图的执行翻译成 SSE 帧，并把结果收进 ``turn``。

    三个隐形的状态得在这里维护，图的钩子给不了：
    - ``thinking``：首帧之前模型还没开始干活，前端靠这对帧挂动画，**任何退出路径
      都必须把 end 补上**，否则动画一直转；
    - ``source``：子 Agent 的 token 要能和主 Agent 区分开，否则前端没法把它挂到
      正在运行的委派任务下面（委派工具的开/结束就是唯一可靠的嵌套信号）；
    - ``buffer``：只在「最后一个模型调用」上累积，否则把「我准备调工具」的碎话
      也拼进最终答案里。
    """
    buffer: list[str] = []
    tool_calls = 0
    source = "main"
    depth = 0
    thinking = True
    yield thinking_event("start")
    config: RunnableConfig = context.agent.config(configurable={"thread_id": session_id})
    if context.callbacks:
        # 只在这一层挂：模型/工具/中间件都不需要知道追踪存在
        config["callbacks"] = list(context.callbacks)
    try:
        with track_failures() as failures:
            async for event in context.agent.graph.astream_events(
                payload, config=config, version="v2"
            ):
                _record(trace, event)
                _collect(turn, event)
                kind = event.get("event")
                name = str(event.get("name", ""))
                if kind == "on_tool_start" and name == DELEGATE_TOOL:
                    depth += 1
                    source = "subagent"
                batch = _frame(event)
                if batch is not None:
                    for frame in batch.frames:
                        if thinking and _is_substantive(frame):
                            thinking = False
                            yield thinking_event("end")
                        if frame == "reset":
                            buffer.clear()
                        elif frame.startswith("token:"):
                            text = frame[len("token:") :]
                            if text:  # 空 token 不发：前端会多出一堆无意义的帧
                                trace.mark_first_token()
                                buffer.append(text)
                                yield token_event(text, source)
                        elif frame.startswith("phase:"):
                            phase, _, label = frame[len("phase:") :].partition("|")
                            trace.phase(phase)
                            yield phase_event(phase, label or phase)
                        elif frame.startswith("todos:"):
                            yield todo_event(json.loads(frame[len("todos:") :]))
                        else:
                            yield frame
                    if batch.tool_call:
                        tool_calls += 1
                if kind == "on_tool_end" and name == DELEGATE_TOOL:
                    depth = max(0, depth - 1)
                    source = "subagent" if depth else "main"
        # 被异常兜底接住的工具没有走正常执行路径，on_tool_end 不会触发：这里补上结束帧，
        # 否则前端会留一张永远转圈的工具卡片。
        for failed_name, preview in failures:
            trace.record_failure(failed_name, _error_type_of(preview))
            yield tool_end_event(failed_name, preview)  # ok/errorType 从失败信封里读
    finally:
        if thinking:  # 一个 token 都没吐就结束（或抛错）时，动画也得停
            yield thinking_event("end")

    turn.answer = "".join(buffer).strip()
    # 累加而不是覆盖：评审打回会重跑 ``_stream``，覆盖会让 done 帧只报最后一次尝试的
    # 工具数——客户端看到的比服务端 trace 少，两边对账时查不出到底谁错了。
    turn.tool_calls += tool_calls
    turn.pending = await _pending_of(context, session_id)


def _route_context(history: list[Any]) -> str:
    """最近几条用户提问，交给路由判断「第二家呢」在问谁。

    只取用户说过的话：模型自己的回答可能很长，而路由要的是「上文在讨论什么」。
    """
    said = [
        str(message.content)
        for message in history
        if isinstance(message, HumanMessage) and isinstance(message.content, str)
    ]
    return "\n".join(text[:200] for text in said[-3:])


async def _review_of(context: AppContext, session_id: str) -> dict[str, Any] | None:
    """本轮/上一轮的评审结论。没评审过就是 null。"""
    state = await context.agent.graph.aget_state({"configurable": {"thread_id": session_id}})
    review = (state.values or {}).get("review_result")
    return review if isinstance(review, dict) else None


async def _save_review(context: AppContext, session_id: str, review: dict[str, Any] | None) -> None:
    """把本轮评审结论补写回图状态。

    评审发生在图外（就是这个文件里的循环），所以只能事后写。写进去的意义是：
    刷新页面之后 ``GET /chat/{id}/state`` 还能读到与实时那一帧相同的结论。
    写失败只记日志——评审是可观测数据，不能让一帧警告把已经成功的答案变成报错。
    """
    if review is None:
        return  # 没评审的回合不用写：initial 已经把它清成 null
    try:
        await context.agent.graph.aupdate_state(
            {"configurable": {"thread_id": session_id}}, {"review_result": review}
        )
    except Exception as exc:
        logger.warning("评审结论未能写回状态：%s", exc)


async def _pending_of(context: AppContext, session_id: str) -> dict[str, Any] | None:
    """从图状态里读「是不是停在一个中断上」。没有 checkpointer 时永远返回 None。

    不限定 ``kind == approval``：审批与「缺订单字段」都是中断，前端要靠 ``kind``
    选哪一种卡片。这里只负责把中断原样抬出去，不替前端做决定。
    """
    state = await context.agent.graph.aget_state({"configurable": {"thread_id": session_id}})
    for task in getattr(state, "tasks", ()):
        for item in getattr(task, "interrupts", ()):
            value = item.value
            if not isinstance(value, Mapping) or not value.get("kind"):
                continue
            return {**value, "approvalId": str(getattr(item, "id", ""))}
    return None


def _pending_frame(pending: dict[str, Any]) -> str:
    """把待处理的中断编码成一帧。审批走 ``approval``，其余走 ``interrupt``。"""
    if pending.get("kind") == "approval":
        return approval_event(pending)
    return interrupt_event(pending)


def _no_answer() -> str:
    # 模型没吐字（例如只回了一条带 tool_calls 的空消息）：与其给空答案，
    # 不如明确告诉前端这一轮没有产出。
    return error_event(BusinessError("模型没有给出回答", hint="换个说法再问一次"))


def _crashed() -> str:
    return error_event(
        InfrastructureError("对话中断", hint="可重试一次；仍失败请附上 request_id 反馈")
    )


def _frame(event: Mapping[str, Any]) -> _Frames | None:
    """把 langgraph 事件翻译成若干帧 SSE。

    返回一批而不是一帧：一次 ``on_tool_start`` 要同时发 ``tool_args`` 和
    ``tool_start``。两个事件分开是有用的——``tool_args`` 告诉前端「参数已成形、
    原地更新这张卡片」，``tool_start`` 告诉它「开始执行」（这时才转圈）。
    """
    kind = event["event"]
    if kind == "on_chat_model_start":
        # 一轮里模型会被调用多次（工具前后各一次）：调用方据此清空 buffer，
        # 否则把「我准备调工具」的碎话也拼进最终答案里。
        return _Frames(("reset",))
    if kind == "on_chat_model_stream":
        return _Frames((f"token:{_chunk_text(event)}",))
    if kind == "on_tool_start":
        name = str(event.get("name", ""))
        tool_id = str(event.get("run_id", ""))
        arguments = event["data"].get("input")
        return _Frames(
            (
                tool_args_event(tool_id, name, arguments),
                tool_start_event(name, arguments, tool_id),
            ),
            tool_call=True,
        )
    if kind == "on_tool_end":
        name = str(event.get("name", ""))
        tool_id = str(event.get("run_id", ""))
        output = _text_of(event["data"].get("output"))
        return _Frames(
            (tool_result_event(name, output, tool_id), tool_end_event(name, output, tool_id))
        )
    if kind == "on_chain_stream":
        frame = _phase_frame(event)
        return _Frames((frame,)) if frame else None
    return None


def _is_substantive(frame: str) -> bool:
    """这一帧算不算「模型开始干活了」。``reset`` 只是清 buffer，不算。"""
    return frame != "reset"


def _replay_unsafe(span: ToolSpan) -> bool:
    """这一次工具调用重跑会重复劳动吗？失败的调用没产生副作用，重跑是安全的。"""
    if not span.ok:
        return False
    return is_write_tool(span.name) or span.name == DELEGATE_TOOL


def _not_replayable(trace: TraceRecorder) -> bool:
    """本轮的任一次调用是否已经产生了「重跑会重复」的副作用。"""
    return any(_replay_unsafe(span) for span in trace.tools)


def _error_type_of(preview: str) -> str | None:
    try:
        payload = json.loads(preview)
    except ValueError:
        return None
    value = payload.get("error_type") if isinstance(payload, dict) else None
    return value if isinstance(value, str) else None


def _cards_of(turn: TurnState) -> tuple[DisplayToolCall, ...]:
    """把这一轮攒下的工具卡片抬成可存储的形状。"""
    return tuple(
        DisplayToolCall(
            id=card["id"],
            name=card["name"],
            args=card["args"],
            preview=card["preview"],
            status=card["status"],
        )
        for card in turn.cards
    )


def _brief(value: Any) -> str:
    """参数压成一行摘要：历史是给人看的，全文在 trace 与日志里。"""
    if isinstance(value, str):
        return value[:_CARD_LIMIT]
    try:
        text = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError):
        text = str(value)
    return text[:_CARD_LIMIT]


def _collect(turn: TurnState, event: Mapping[str, Any]) -> None:
    """把工具事件收成历史卡片。按 run_id 配对：同名工具一轮里会被调多次。"""
    kind = event.get("event")
    run_id = str(event.get("run_id", ""))
    if kind == "on_tool_start":
        if len(turn.cards) < _MAX_CARDS:
            turn.cards.append(
                {
                    "id": run_id,
                    "name": str(event.get("name", "")),
                    "args": _brief(event["data"].get("input")),
                    "preview": "",
                    "status": "running",
                }
            )
        return
    if kind != "on_tool_end":
        return
    output = _text_of(event["data"].get("output"))
    ok, _ = _read_status(output)
    for card in reversed(turn.cards):
        if card["id"] == run_id:
            card["preview"] = output[:_CARD_LIMIT]
            card["status"] = "ok" if ok else "failed"
            break


def _record(trace: TraceRecorder, event: Mapping[str, Any]) -> None:
    """把工具与模型事件记进 trace。用 run_id 而不是名字配对：同一轮里同名工具会被调多次。"""
    kind = event.get("event")
    run_id = str(event.get("run_id", ""))
    if kind == "on_chat_model_start":
        trace.model_started(run_id, str(event.get("name", "")))
    elif kind == "on_chat_model_end":
        trace.model_finished(
            run_id, str(event.get("name", "")), event.get("data", {}).get("output")
        )
    elif kind == "on_tool_start":
        trace.tool_started(run_id, str(event.get("name", "")))
    elif kind == "on_tool_end":
        output = event["data"].get("output")
        ok, error_type = _read_status(_text_of(output))
        trace.tool_finished(run_id, str(event.get("name", "")), ok=ok, error_type=error_type)


async def _persist(coro: Awaitable[Any], what: str) -> None:
    """落库失败只记日志——答案已经在手里，终止帧不能因为存储抖动而消失。

    done 帧在异常边界之外曾经是「答案已发完、界面永远转圈」的直接原因：
    Mongo 抖动或会话被 LRU 淘汰时 aappend/asave 抛出异常穿过生成器，
    SSE 直接断掉，既没有 done 也没有 error。
    """
    try:
        await coro
    except Exception as exc:
        logger.exception("%s 落库失败，记录可能不完整（答案仍照常发出）：%s", what, exc)


async def _save_trace(
    context: AppContext, trace: TraceRecorder, *, status: str, error: str | None = None
) -> None:
    # 开关是「要不要落库」，不是「落了但不给看」：关掉后请求路径上连一次写入都不做。
    if not context.harness.trace_phase_transitions:
        return
    await context.traces.asave(trace.finish(status=status, error=error))


def _phase_frame(event: Mapping[str, Any]) -> str | None:
    """把 state 更新翻译成 phase / todos 帧。

    langgraph 的 chunk 有两种形状：中间件写入是**平铺**的（``{"phase": ...}``），
    节点写入嵌在节点名下面（``{"tools": {"todos": [...]}}``）。只认平铺形状会漏掉
    工具写的字段——待办就完全到不了前端，而且没有任何报错。所以两层都看。
    """
    chunk = event["data"].get("chunk")
    if not isinstance(chunk, Mapping):
        return None

    todos = _dig(chunk, "todos")
    if isinstance(todos, list):
        return f"todos:{json.dumps(todos, ensure_ascii=False)}"
    # 阶段只认平铺的 chunk：中间件的写入会同时以「平铺」和「中间件名下」两种形状出现，
    # 两层都收会让每个阶段发两遍，前端进度条看起来像在原地跳。
    phase = chunk.get("phase")
    if not isinstance(phase, str):
        return None
    label = chunk.get("phase_label")
    return f"phase:{phase}|{label if isinstance(label, str) and label else phase}"


def _dig(chunk: Mapping[str, Any], key: str) -> Any:
    """先看平铺，再看一层嵌套（节点名 → 状态增量）。

    工具写 state 是用 ``Command``：它的更新嵌在节点名下（``{"tools": {"todos": ...}}``），
    只认平铺形状就会漏掉工具写的字段——待办到不了前端，而且没有任何报错。
    """
    if key in chunk:
        return chunk[key]
    for value in chunk.values():
        if isinstance(value, Mapping) and key in value:
            return value[key]
    return None


def _text_of(output: Any) -> str:
    """工具输出是 ToolMessage，不是字符串：直接 str() 会把整个对象 repr 发给前端。"""
    content = getattr(output, "content", output)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(block.get("text", "")) if isinstance(block, dict) else str(block)
            for block in content
        )
    return str(content)


def _chunk_text(event: Mapping[str, Any]) -> str:
    """从 on_chat_model_stream 事件里抠出文本。内容块的形态由模型厂商决定。"""
    chunk = event["data"].get("chunk")
    content = getattr(chunk, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts)
    return ""
