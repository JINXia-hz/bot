"""kuzu 图数据库连接管理。

提供单例模式的数据库连接，确保整个应用使用同一个 kuzu 实例。
通过 threading.Lock 保护首次创建，避免多线程并发时的 check-then-act 竞态。
"""

import logging
import os
import threading
from pathlib import Path
from kuzu import Connection, Database

# 确保无论从哪个入口启动，.env 都能被加载到 os.environ
# bot.py 也会加载，此处作为兜底，避免 nb run 等入口遗漏
try:
    from dotenv import load_dotenv
    _env_path = Path(__file__).resolve().parent.parent.parent / ".env"
    if _env_path.exists():
        # override=True 确保 .env 中的值优先于已存在的环境变量
        load_dotenv(dotenv_path=_env_path, override=True)
except Exception:
    pass


_db: Database | None = None
_conn: Connection | None = None
_lock = threading.Lock()


def get_db_path() -> Path:
    """获取数据库目录路径。

    从环境变量 KUZU_DB_PATH 读取，默认为 data/bot.kuzu。
    会相对于项目根目录解析。
    """
    env_path = os.getenv("KUZU_DB_PATH") or "data/bot.kuzu"
    # 项目根目录：src/graph/connection.py → src/graph → src → 根
    base = Path(__file__).resolve().parent.parent.parent
    return base / env_path


def get_connection() -> Connection:
    """获取（或创建）kuzu 数据库连接。

    首次调用时自动创建 Database 和 Connection，
    后续调用返回同一个连接实例。通过 ``_lock`` 保护首次创建，
    避免多线程并发场景下重复实例化导致的连接泄漏。

    Returns:
        kuzu Connection 实例
    """
    global _db, _conn
    if _conn is None:
        with _lock:
            # double-checked locking：拿到锁后再确认一次
            if _conn is not None:
                return _conn
            # 使用绝对路径，避免相对路径在部分环境下解析异常
            db_path = get_db_path().resolve()
            logger_db = logging.getLogger("bot.db")
            logger_db.info(f"[db] 使用数据库路径: {db_path}")
            db_dir = db_path.parent

            # 确保父目录存在；kuzu 不会自动创建缺失的目录
            if not db_dir.exists():
                db_dir.mkdir(parents=True, exist_ok=True)
            if not db_dir.exists():
                raise RuntimeError(f"无法创建数据库目录: {db_dir}")

            try:
                _db = Database(str(db_path))
                _conn = Connection(_db)
            except RuntimeError as e:
                # 中文/特殊字符路径在部分 kuzu 版本下会触发 IO 异常
                if not str(db_path).isascii():
                    raise RuntimeError(
                        f"无法打开 kuzu 数据库: {db_path}\n"
                        "路径包含中文或特殊字符，请在 .env 中将 KUZU_DB_PATH "
                        "设置为纯英文绝对路径（例如 D:/kuzu_data/bot.kuzu）。"
                    ) from e
                raise
    return _conn


def close_connection() -> None:
    """关闭 kuzu 数据库连接。"""
    global _db, _conn
    _conn = None
    _db = None


def reset_database() -> None:
    """重置数据库（仅用于开发/测试）。

    关闭当前连接并删除数据库目录。
    """
    import shutil

    global _db, _conn
    close_connection()
    db_path = get_db_path()
    if db_path.exists():
        shutil.rmtree(db_path)


def init_database() -> Connection:
    """初始化数据库：获取连接并创建 schema。

    应用的启动入口应调用此函数。

    Returns:
        初始化后的 kuzu Connection
    """
    from src.graph.schema import init_schema  # 局部 import：避免顶层循环依赖

    conn = get_connection()
    init_schema(conn)
    return conn