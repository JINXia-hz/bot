"""NoneBot2 消息监听插件。

监听群聊消息：无向消息只存储；有向消息（@bot）经编排器处理并回复。
编排器是同步的（kuzu + LLM HTTP），一律经 anyio.to_thread 移出事件循环。
"""

import logging
import re

import anyio
from nonebot import get_bot, get_driver, on_message
from nonebot.adapters.onebot.v11 import Bot, GroupMessageEvent

from src.pipeline.orchestrator import Orchestrator
from src.pipeline.scheduler import Scheduler

logger = logging.getLogger(__name__)

# 启动时由 bot.py 注入
_orchestrator: Orchestrator | None = None
_scheduler: Scheduler | None = None


def inject(orchestrator: Orchestrator, scheduler: Scheduler) -> None:
    """注入业务组件，并把群消息发送回调接入调度器。"""
    global _orchestrator, _scheduler
    _orchestrator = orchestrator
    _scheduler = scheduler
    scheduler.set_sender(_send_to_group)


async def _send_to_group(group_id: str, text: str) -> None:
    """调度器的群消息发送回调。"""
    bot = get_bot()
    await bot.send_group_msg(group_id=int(group_id), message=text)


async def _is_at_bot(event: GroupMessageEvent) -> bool:
    """判断消息是否 @了机器人。"""
    if event.is_tome():
        return True
    # 部分协议可能不支持 is_tome()，备用检查 @bot 关键词
    return str(event.get_message()).strip().startswith("@bot")


_MENTION_RE = re.compile(r"@([^\s@]+)")


async def _resolve_qq_to_name(bot: Bot, group_id: int, qq: str) -> str:
    """通过 OneBot V11 接口把 qq 号解析成群名片/昵称，失败时返回 qq 号。"""
    try:
        info = await bot.get_group_member_info(group_id=group_id, user_id=int(qq), no_cache=False)
        if isinstance(info, dict):
            return info.get("card") or info.get("nickname") or qq
        return getattr(info, "card", None) or getattr(info, "nickname", None) or qq
    except Exception:
        return qq


async def _extract_mentions(bot: Bot, event: GroupMessageEvent) -> list[str]:
    """提取消息中 @ 的用户（排除 bot 自己）。

    同时处理两种情况：
      1. 真实的 OneBot at segment：解析成群名片/昵称；
      2. 纯文本里的 @昵称：兼容某些客户端没有发出 at segment 的场景。
    """
    self_id = str(bot.self_id) if bot.self_id else None
    group_id = event.group_id
    mentioned: set[str] = set()

    # 1. 真实 at segment
    for seg in event.get_message():
        if seg.type == "at":
            qq = seg.data.get("qq")
            if qq is None:
                continue
            qq_str = str(qq)
            if self_id is not None and qq_str == self_id:
                continue
            name = await _resolve_qq_to_name(bot, group_id, qq_str)
            if name:
                mentioned.add(name)

    # 2. 文本中的 @昵称
    for m in _MENTION_RE.finditer(event.get_plaintext()):
        name = m.group(1).strip()
        if not name or name.lower() == "bot":
            continue
        if self_id is not None and name == self_id:
            continue
        mentioned.add(name)

    return list(mentioned)


all_messages = on_message(priority=100, block=False)


@all_messages.handle()
async def handle_all_messages(bot: Bot, event: GroupMessageEvent):
    """收集所有群聊消息：无向存储，有向触发编排器。"""
    if not isinstance(event, GroupMessageEvent):
        return

    raw_msg = event.get_plaintext().strip()
    if not raw_msg:
        return

    sender = event.sender.nickname or str(event.user_id)
    group_id = str(event.group_id)
    is_directed = await _is_at_bot(event)

    if _orchestrator is None:
        # 业务组件尚未注入（启动中）：不丢消息，但明确告知
        if is_directed:
            await bot.send(event, "⏳ 机器人正在启动，请稍后再试")
        return

    if not is_directed:
        _orchestrator.record_message(raw_msg, sender, group_id)
        return

    mentions = await _extract_mentions(bot, event)
    logger.info(f"[listener] 有向消息: {sender}: {raw_msg[:50]} mentions={mentions}")
    try:
        response = await anyio.to_thread.run_sync(
            lambda: _orchestrator.on_directed_message(raw_msg, sender, group_id, mentions)
        )
        if response:
            await bot.send(event, response)
    except Exception as e:
        logger.error(f"[listener] 处理消息出错: {e}", exc_info=True)
        await bot.send(event, "❌ 处理失败，请稍后再试")


# ── 生命周期钩子 ────────────────────────────────────

try:
    driver = get_driver()
except ValueError:
    # 在测试等未初始化 NoneBot 的环境中允许导入本模块
    driver = None


if driver is not None:

    @driver.on_startup
    async def on_startup():
        logger.info("[bot] 插件层启动")
        if _scheduler:
            _scheduler.start()

    @driver.on_shutdown
    async def on_shutdown():
        logger.info("[bot] 插件层关闭")
        if _scheduler:
            _scheduler.shutdown()
