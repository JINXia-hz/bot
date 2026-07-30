"""全局配置。

全项目唯一的配置入口：所有环境变量在此处收编为类型化的 Settings，
业务代码一律通过 get_settings() 读取，禁止直接调用 os.getenv。
"""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """应用配置，从环境变量 / 项目根目录 .env 加载。"""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM
    llm_api_key: str = ""
    llm_base_url: str = "https://api.deepseek.com"
    llm_model: str = "deepseek-chat"

    # 目标群
    target_group_id: str = ""

    # 数据库
    kuzu_db_path: str = "data/bot.kuzu"

    # 定时任务
    scheduled_check_interval: int = 30  # 定时回复检查间隔（秒）
    auto_settle_check_interval: int = 60  # 自动结算检查间隔（秒）
    auto_settle_hours: int = 24  # 事件创建后自动结算时间（小时）
    cleanup_interval_minutes: int = 10  # 清理任务间隔（分钟）

    # 消息窗口
    undirected_window_minutes: int = 30  # 无向消息上下文窗口
    undirected_retention_minutes: int = 60  # 无向消息保留时长

    # LLM 上下文规模
    context_interval_messages: int = 30  # 区间消息最多取多少条
    context_per_speaker_limit: int = 12  # 每个发言者追溯最近多少条

    @property
    def db_path(self) -> Path:
        """数据库目录的绝对路径（相对路径基于项目根目录解析）。"""
        p = Path(self.kuzu_db_path)
        return p if p.is_absolute() else PROJECT_ROOT / p


@lru_cache
def get_settings() -> Settings:
    """获取全局配置单例。测试可用 get_settings.cache_clear() 重置。"""
    return Settings()
