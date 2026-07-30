"""bot 启动入口。

初始化 NoneBot2 → 加载插件 → 启动时创建业务组件（Orchestrator + Scheduler）
并注入插件层。配置一律来自 src.config.Settings（.env 由 pydantic-settings 加载）。
"""

import logging

import nonebot
from nonebot.adapters.onebot.v11 import Adapter as OneBotV11Adapter

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger("bot")

nonebot.init()
driver = nonebot.get_driver()
driver.register_adapter(OneBotV11Adapter)
nonebot.load_plugins("src/plugins")

from src.config import get_settings  # noqa: E402
from src.pipeline.orchestrator import Orchestrator  # noqa: E402
from src.pipeline.scheduler import Scheduler  # noqa: E402
from src.plugins.listener import inject  # noqa: E402


def setup_bot() -> None:
    """初始化业务组件并注入插件层。"""
    settings = get_settings()
    logger.info("[bot] 正在创建业务组件...")
    orchestrator = Orchestrator()  # Store 首次访问时自动建库建表
    scheduler = Scheduler(orchestrator)
    scheduler.setup(settings.target_group_id)
    inject(orchestrator, scheduler)
    logger.info(f"[bot] 业务组件创建完成，目标群: {settings.target_group_id}")


driver.on_startup(setup_bot)

if __name__ == "__main__":
    logger.info("[bot] 启动中...")
    nonebot.run()
