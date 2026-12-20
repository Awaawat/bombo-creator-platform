"""
配置管理模块
"""
import os
from typing import Optional

from pydantic import BaseModel, Field


class Settings(BaseModel):
    """应用配置"""

    model_config = {"populate_by_name": True}

    # 应用配置
    APP_NAME: str = "BOMBO"
    DEBUG: bool = False
    ENV: str = "development"
    SECRET_KEY: str = "your-secret-key-here"

    # 数据库配置
    DATABASE_URL: str = "postgresql://bombo:bombo123@localhost:5432/bombo"
    DATABASE_POOL_SIZE: int = 10

    # Redis配置
    REDIS_URL: str = "redis://localhost:6379/0"
    REDIS_CACHE_TTL: int = 3600

    # B站爬虫配置
    BILI_COOKIE: Optional[str] = None
    BILI_WBI_KEY: Optional[str] = None
    CRAWLER_PROXY_POOL: Optional[str] = None

    # AI模型配置
    AI_PROVIDER: str = "gemini"  # "gemini" 或 "doubao"
    GEMINI_API_KEY: str = ""
    ARK_API_KEY: str = ""
    OPENROUTER_API_KEY: str = ""
    DOUBAO_MODEL: str = "qwen/qwen3.7-flash"
    ENABLE_AI_ANALYSIS: bool = True

    # 日志配置
    LOG_LEVEL: str = "INFO"

    # 用户自选赛道：24 小时窗口衰退判定
    # 判定口径：24 小时内播放增量（当前播放量 - 24 小时前快照播放量）
    USER_FEED_WINDOW_HOURS: int = 24           # 判定窗口长度（小时）
    USER_FEED_SNAPSHOT_TOLERANCE_HOURS: int = 2 # 窗口快照缺失容错（小时）
    USER_FEED_DECLINE_INCREMENT_THRESHOLD: int = 1000  # 24h 播放增量衰退阈值
    USER_FEED_DECLINE_DRY_RUN: bool = True     # 观察期开关：True 只统计不落库、不解绑
    USER_FEED_DECLINE_DRY_RUN_UNTIL: Optional[str] = "2026-11-27"  # 观察期截止日（含当天），之后自动转正式判定
    USER_FEED_DECLINE_MAX_BATCH_RATIO: float = 0.2  # 批量解绑安全阀：命中比例超限则中止
    USER_FEED_SNAPSHOT_RETENTION_DAYS: int = 30      # 快照保留天数


def _get_settings() -> Settings:
    """从环境变量加载配置"""
    return Settings(
        APP_NAME=os.getenv("APP_NAME", "BOMBO"),
        DEBUG=os.getenv("DEBUG", "false").lower() == "true",
        ENV=os.getenv("ENV", "development"),
        SECRET_KEY=os.getenv("SECRET_KEY", "your-secret-key-here"),
        DATABASE_URL=os.getenv("DATABASE_URL", "postgresql://bombo:bombo123@localhost:5432/bombo"),
        DATABASE_POOL_SIZE=int(os.getenv("DATABASE_POOL_SIZE", "10")),
        REDIS_URL=os.getenv("REDIS_URL", "redis://localhost:6379/0"),
        REDIS_CACHE_TTL=int(os.getenv("REDIS_CACHE_TTL", "3600")),
        BILI_COOKIE=os.getenv("BILI_COOKIE"),
        BILI_WBI_KEY=os.getenv("BILI_WBI_KEY"),
        CRAWLER_PROXY_POOL=os.getenv("CRAWLER_PROXY_POOL"),
        AI_PROVIDER=os.getenv("AI_PROVIDER", "gemini"),
        GEMINI_API_KEY=os.getenv("GEMINI_API_KEY", ""),
        ARK_API_KEY=os.getenv("ARK_API_KEY", ""),
        OPENROUTER_API_KEY=os.getenv("OPENROUTER_API_KEY", ""),
        DOUBAO_MODEL=os.getenv("DOUBAO_MODEL", "qwen/qwen3.7-flash"),
        ENABLE_AI_ANALYSIS=os.getenv("ENABLE_AI_ANALYSIS", "true").lower() == "true",
        LOG_LEVEL=os.getenv("LOG_LEVEL", "INFO"),
        USER_FEED_WINDOW_HOURS=int(os.getenv("USER_FEED_WINDOW_HOURS", "24")),
        USER_FEED_SNAPSHOT_TOLERANCE_HOURS=int(os.getenv("USER_FEED_SNAPSHOT_TOLERANCE_HOURS", "2")),
        USER_FEED_DECLINE_INCREMENT_THRESHOLD=int(os.getenv("USER_FEED_DECLINE_INCREMENT_THRESHOLD", "1000")),
        USER_FEED_DECLINE_DRY_RUN=os.getenv("USER_FEED_DECLINE_DRY_RUN", "true").lower() == "true",
        USER_FEED_DECLINE_DRY_RUN_UNTIL=os.getenv("USER_FEED_DECLINE_DRY_RUN_UNTIL", "2026-11-27"),
        USER_FEED_DECLINE_MAX_BATCH_RATIO=float(os.getenv("USER_FEED_DECLINE_MAX_BATCH_RATIO", "0.2")),
        USER_FEED_SNAPSHOT_RETENTION_DAYS=int(os.getenv("USER_FEED_SNAPSHOT_RETENTION_DAYS", "30")),
    )


settings = _get_settings()
