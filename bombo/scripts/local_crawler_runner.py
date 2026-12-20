"""
本地运行的独立爬虫任务程序（长期执行）

运行以下任务：
1. hourly_video_update - 每小时快照采集（带反爬策略）每小时执行
2. hourly_user_feed_update - 每小时用户订阅更新（带反爬策略）每小时执行
3. daily_keyword_refresh - 每日关键词刷新 每天 10:00 执行
4. daily_featured_settlement - 每日上榜结算 每天 22:00 执行

使用方法：
    python scripts/local_crawler_runner.py           # 启动调度器（长期执行）
    python scripts/local_crawler_runner.py hourly    # 只运行小时级任务（单次）
    python scripts/local_crawler_runner.py daily     # 只运行日级任务（单次）
"""
import sys
import os
import io
import json
import time
import random
import argparse
from datetime import datetime, date, timedelta
from typing import Optional, Dict, Callable, Any

# 添加项目根目录到 path
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 设置环境变量（对子进程生效）
os.environ.setdefault("PYTHONIOENCODING", "utf-8")

# 强制 stdout/stderr 使用 UTF-8
# Windows 下 stdout 重定向到文件时默认使用 GBK，会导致日志中文乱码；
# PYTHONIOENCODING 必须在解释器启动前设置才有效，运行期只能 reconfigure
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

# 数据库配置：默认使用本地 PostgreSQL（与后端 src/config.py 保持一致）
# 如需切换到云库，设置环境变量 DATABASE_URL 即可覆盖
os.environ.setdefault("DATABASE_URL", "postgresql://bombo:bombo123@localhost:5432/bombo")

# Brotli解压patch（修复aiohttp兼容性问题）
try:
    import brotlicffi
    _orig_decompress = brotlicffi.Decompressor.decompress
    def _patched_decompress(self, data, max_length=None):
        return _orig_decompress(self, data)
    brotlicffi.Decompressor.decompress = _patched_decompress
except ImportError:
    pass


def safe_print(msg: str) -> None:
    """安全打印，支持中文"""
    try:
        print(msg)
    except Exception:
        # 尝试转义无法编码的字符
        print(msg.encode("utf-8", errors="replace").decode("utf-8", errors="replace"))


def hourly_video_update() -> dict:
    """
    小时级任务1: 快照采集
    从 monitor_pool 采集所有视频的快照数据
    """
    from src.services.snapshot_service import SnapshotService
    from src.services.monitor_pool_service import MonitorPoolService

    safe_print(f"[{datetime.now().isoformat()}] Starting hourly_video_update...")

    snapshot_service = SnapshotService()
    monitor_service = MonitorPoolService()

    view_today_sync_count = 0
    max_online_updated_count = 0

    def on_each_capture(data: dict) -> None:
        nonlocal view_today_sync_count, max_online_updated_count
        try:
            bvid = data["bvid"]
            online_count = data.get("online_count", 0) or 0
            author_mid = data.get("author_mid", "")

            monitor_service.update_video_views(
                bvid=bvid,
                view_today=data["view_count"],
                like_count=data.get("like_count"),
                favorite_count=data.get("favorite_count"),
                reply_count=data.get("reply_count"),
                coin_count=data.get("coin_count"),
                share_count=data.get("share_count"),
                danmu_count=data.get("danmu_count"),
                online_count=online_count,
            )
            view_today_sync_count += 1

            if online_count > 0:
                monitor_service.update_max_online_today(bvid, online_count)
                max_online_updated_count += 1

            if author_mid:
                monitor_service.update_author_mid_if_null(bvid, author_mid)

        except Exception as e:
            safe_print(f"  Failed to sync data for {data['bvid']}: {e}")

    def progress_callback(current: int, total: int) -> None:
        if current % 50 == 0 or current == total:
            safe_print(f"[{datetime.now().isoformat()}] Snapshot progress: {current}/{total}")

    snapshot_result = snapshot_service.capture_all_monitoring_snapshots(
        progress_callback=progress_callback,
        on_each_capture=on_each_capture,
        batch_size=100,
        status="",  # 不区分状态，采集所有视频
    )

    safe_print(f"  Monitoring snapshots: total={snapshot_result['total']}, success={snapshot_result['success']}, failed={snapshot_result['failed']}")
    safe_print(f"  view_today synced: {view_today_sync_count} videos")
    safe_print(f"  max_online_today updated: {max_online_updated_count} videos")

    return {
        "snapshot": snapshot_result,
        "view_today_sync": view_today_sync_count,
        "max_online_updated": max_online_updated_count,
    }


def daily_keyword_refresh() -> dict:
    """
    日级任务1: 每日关键词刷新
    清理衰退视频 + 刷新搜索关键词
    """
    from src.tasks.user_feed_tasks import daily_keyword_refresh_task

    safe_print(f"[{datetime.now().isoformat()}] Starting daily_keyword_refresh...")
    result = daily_keyword_refresh_task()
    safe_print(f"  Result: {result}")
    return result


def daily_featured_settlement() -> dict:
    """
    日级任务2: 每日上榜结算
    根据 max_online_today 判定上榜/下榜
    """
    from src.tasks.user_feed_tasks import daily_featured_settlement_task

    safe_print(f"[{datetime.now().isoformat()}] Starting daily_featured_settlement...")
    result = daily_featured_settlement_task()
    safe_print(f"  Result: {result}")
    return result


def hourly_user_feed_update() -> dict:
    """
    小时级任务2: 用户订阅视频更新
    更新 user_monitor_pool 中所有视频的播放数据和在线人数
    """
    import asyncio
    from src.services.user_monitor_service import UserMonitorService
    from src.crawlers.anti_crawler import get_anti_crawler
    from bilibili_api import video as bilibili_video, Credential
    from src.config import settings

    safe_print(f"[{datetime.now().isoformat()}] Starting hourly_user_feed_update...")

    def _create_credential():
        if settings.BILI_COOKIE:
            cookie_dict = {}
            for item in settings.BILI_COOKIE.split(";"):
                item = item.strip()
                if "=" in item:
                    key, value = item.split("=", 1)
                    cookie_dict[key.strip()] = value.strip()
            return Credential(
                sessdata=cookie_dict.get("SESSDATA"),
                bili_jct=cookie_dict.get("bili_jct"),
                buvid3=cookie_dict.get("BUVID3")
            )
        return Credential()

    async def _get_video_detail_with_retry(bvid: str, credential: Credential, max_retries: int = 3):
        """带重试机制的视频详情获取（处理412错误）"""
        import httpx

        base_delay = 2
        for attempt in range(max_retries):
            try:
                v = bilibili_video.Video(bvid=bvid, credential=credential)
                detail = await v.get_info()
                if detail and detail.get("bvid"):
                    return detail
                return None
            except Exception as e:
                error_str = str(e)
                is_412 = (
                    "412" in error_str or
                    "status code 412" in error_str.lower() or
                    isinstance(e, httpx.HTTPStatusError) and e.response.status_code == 412
                )

                if is_412 and attempt < max_retries - 1:
                    delay = min(base_delay * (2 ** attempt) + random.uniform(0.5, 2), 30)
                    safe_print(f"  412 error for {bvid}, retry {attempt + 1}/{max_retries}, waiting {delay:.2f}s")
                    await asyncio.sleep(delay)
                    continue

                return None
        return None

    async def _do_update():
        monitor_service = UserMonitorService()
        credential = _create_credential()
        anti_crawler = get_anti_crawler()

        updated_count = 0
        error_count = 0
        snapshot_count = 0
        updated_bvids = []

        # 本轮采集统一归属到任务启动时所在的整点（captured_at 必须整点对齐）
        snapshot_hour = monitor_service.align_to_hour(datetime.now())

        for video in monitor_service.iter_all_monitoring_videos(limit=5000, batch_size=100):
            try:
                # 随机延时 2-5 秒，避免B站风控
                await asyncio.sleep(random.uniform(2, 5))

                # 获取视频最新数据（带重试）
                detail = await _get_video_detail_with_retry(video.bvid, credential)
                if not detail:
                    error_count += 1
                    continue

                stat = detail.get("stat", {})
                view_count = stat.get("view", 0)

                # 获取在线人数
                online_count = 0
                try:
                    cid = detail.get("pages", [{}])[0].get("cid", 0) if detail.get("pages") else 0
                    if cid:
                        online_api = f"https://api.bilibili.com/x/player/online/total?bvid={video.bvid}&cid={cid}"
                        import requests
                        resp = requests.get(online_api, headers=anti_crawler.get_headers(), timeout=10)
                        data = resp.json()
                        if data.get("code") == 0:
                            online_count = int(data.get("data", {}).get("total", 0) or data.get("data", {}).get("online", 0))
                except Exception:
                    pass

                # 更新统计数据
                monitor_service.update_video_stats(
                    bvid=video.bvid,
                    view_today=view_count,
                    like_count=stat.get("like", 0),
                    favorite_count=stat.get("favorite", 0),
                    reply_count=stat.get("reply", 0),
                    coin_count=stat.get("coin", 0),
                    share_count=stat.get("share", 0),
                    danmu_count=stat.get("danmaku", 0),
                    online_count=online_count,
                )

                # 写入小时级快照（captured_at 整点对齐，24h 窗口查找依赖这一点）
                monitor_service.save_snapshot(
                    bvid=video.bvid,
                    keyword=video.keyword,
                    view_count=view_count,
                    like_count=stat.get("like", 0),
                    favorite_count=stat.get("favorite", 0),
                    reply_count=stat.get("reply", 0),
                    online_count=online_count,
                    captured_at=snapshot_hour,
                )
                snapshot_count += 1

                # 更新最大在线人数（只增不减）
                if online_count > 0:
                    monitor_service.update_max_online_today(video.bvid, online_count)

                updated_count += 1
                updated_bvids.append(video.bvid)

            except Exception as e:
                error_count += 1
                safe_print(f"  Error processing {video.bvid}: {e}")
                continue

        # 按 24 小时窗口回写基线与增速（无窗口的视频保持原值，不写 0）
        growth_stats = monitor_service.batch_update_window_growth(updated_bvids, datetime.now())
        safe_print(
            f"  Window growth: found={growth_stats['window_found']}, updated={growth_stats['updated']}, "
            f"no_window={growth_stats['no_window']}, exact={growth_stats['offset_exact']}, "
            f"fallback={growth_stats['offset_fallback']}, max_offset={growth_stats['max_offset_hours']}h"
        )

        return {
            "updated_count": updated_count,
            "error_count": error_count,
            "snapshot_count": snapshot_count,
            "growth": growth_stats,
        }

    return asyncio.run(_do_update())


def run_hourly_tasks():
    """运行小时级任务"""
    safe_print("=" * 60)
    safe_print(f"[{datetime.now().isoformat()}] Running HOURLY tasks...")
    safe_print("=" * 60)

    # 任务1: 快照采集
    safe_print("\n[1/2] Running hourly_video_update...")
    result1 = hourly_video_update()
    safe_print(f"  Completed: {result1}")

    # 任务间延时
    safe_print("\n  Waiting 60 seconds before next task...")
    time.sleep(60)

    # 任务2: 用户订阅更新
    safe_print("\n[2/2] Running hourly_user_feed_update...")
    result2 = hourly_user_feed_update()
    safe_print(f"  Completed: {result2}")

    return {"hourly_video_update": result1, "hourly_user_feed_update": result2}


def run_daily_tasks():
    """运行日级任务"""
    safe_print("=" * 60)
    safe_print(f"[{datetime.now().isoformat()}] Running DAILY tasks...")
    safe_print("=" * 60)

    # 任务1: 关键词刷新
    safe_print("\n[1/2] Running daily_keyword_refresh...")
    result1 = daily_keyword_refresh()
    safe_print(f"  Completed: {result1}")

    # 任务间延时
    safe_print("\n  Waiting 30 seconds before next task...")
    time.sleep(30)

    # 任务2: 上榜结算
    safe_print("\n[2/2] Running daily_featured_settlement...")
    result2 = daily_featured_settlement()
    safe_print(f"  Completed: {result2}")

    return {"daily_keyword_refresh": result1, "daily_featured_settlement": result2}


def run_all_tasks():
    """运行所有任务"""
    safe_print("=" * 60)
    safe_print(f"[{datetime.now().isoformat()}] Running ALL local tasks...")
    safe_print("=" * 60)

    results = {}

    # 运行小时级任务
    results.update(run_hourly_tasks())

    safe_print("\n" + "=" * 60)
    safe_print(f"[{datetime.now().isoformat()}] All tasks completed!")
    safe_print("=" * 60)

    return results


# =============================================================================
# 调度器相关
# =============================================================================

# 任务执行时间配置
SCHEDULE_HOURLY_MINUTE = 5           # 小时级任务在每小时的第5分钟执行
SCHEDULE_USER_FEED_MINUTE = 10       # 用户订阅更新在每小时的第10分钟执行
SCHEDULE_KEYWORD_REFRESH_HOUR = 10   # 关键词刷新在每天10:00执行
SCHEDULE_SETTLEMENT_HOUR = 22        # 上榜结算在每天22:00执行

# 调度状态文件：持久化各任务的上次执行时间
# 作用：进程重启后不重复触发同一个任务，同时能补跑错过的时间点
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCHEDULER_STATE_FILE = os.path.join(PROJECT_ROOT, "logs", "scheduler_state.json")


def _load_state() -> Dict[str, Any]:
    """读取调度状态文件"""
    try:
        with io.open(SCHEDULER_STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _save_state(state: Dict[str, Any]) -> None:
    """写入调度状态文件"""
    try:
        os.makedirs(os.path.dirname(SCHEDULER_STATE_FILE), exist_ok=True)
        with io.open(SCHEDULER_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception as e:
        safe_print(f"  Failed to save scheduler state: {e}")


def _parse_datetime(value: Any) -> Optional[datetime]:
    """解析状态文件中的时间字符串"""
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _parse_date(value: Any) -> Optional[date]:
    """解析状态文件中的日期字符串"""
    if not value:
        return None
    try:
        return date.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _next_clock(minute: int, base: datetime) -> datetime:
    """返回 base 之后下一个「分钟数为 minute」的整点时刻（严格晚于 base）"""
    target = base.replace(minute=minute, second=0, microsecond=0)
    if target <= base:
        target += timedelta(hours=1)
    return target


class PeriodicTask:
    """周期任务（如每小时第5分钟执行）

    以「下次执行时刻」驱动，而不是判断「当前分钟是否等于N」。
    这样即使某个任务执行很久阻塞了调度循环，被挤掉的触发点也会被补上。
    """

    def __init__(self, name: str, minute: int, runner: Callable[[], Any]) -> None:
        self.name = name
        self.minute = minute
        self.runner = runner
        self.last_run: Optional[datetime] = None
        self.next_due: Optional[datetime] = None

    def init(self, now: datetime, saved: Optional[datetime]) -> None:
        """根据持久化状态计算下次执行时刻"""
        self.last_run = saved
        if saved:
            self.next_due = _next_clock(self.minute, saved)
        else:
            # 从未执行过：等待下一个整点，不在启动时立即补跑
            self.next_due = _next_clock(self.minute, now)

    def due(self, now: datetime) -> bool:
        """是否到达执行时刻"""
        return self.next_due is not None and now >= self.next_due

    def mark_run(self, now: datetime) -> None:
        """记录本次执行，并推进到下一个执行时刻"""
        self.last_run = now
        self.next_due = _next_clock(self.minute, now)

    def state(self) -> Dict[str, Any]:
        return {"last_run": self.last_run.isoformat() if self.last_run else None}


class DailyTask:
    """日级任务（如每天10:00执行一次）"""

    def __init__(self, name: str, hour: int, minute: int, runner: Callable[[], Any]) -> None:
        self.name = name
        self.hour = hour
        self.minute = minute
        self.runner = runner
        self.last_run_date: Optional[date] = None
        self.next_due: Optional[datetime] = None

    def init(self, now: datetime, saved: Optional[date]) -> None:
        """根据持久化状态计算下次执行时刻"""
        self.last_run_date = saved
        target = now.replace(hour=self.hour, minute=self.minute, second=0, microsecond=0)
        if saved is None:
            # 从未执行过：等到今天（或明天）的计划时刻，不在启动时立即补跑
            self.next_due = target if target > now else target + timedelta(days=1)
        elif saved == now.date():
            self.next_due = target + timedelta(days=1)
        else:
            # 上次执行在今天之前，且今天的计划时刻已过 -> 启动时补跑
            self.next_due = now if target <= now else target

    def due(self, now: datetime) -> bool:
        """是否到达执行时刻"""
        return self.next_due is not None and now >= self.next_due

    def mark_run(self, now: datetime) -> None:
        """记录本次执行，并推进到明天同一时刻"""
        self.last_run_date = now.date()
        target = now.replace(hour=self.hour, minute=self.minute, second=0, microsecond=0)
        self.next_due = target + timedelta(days=1)

    def state(self) -> Dict[str, Any]:
        return {"last_run": self.last_run_date.isoformat() if self.last_run_date else None}


def run_scheduler():
    """长期运行的调度器主循环"""
    state = _load_state()

    tasks = [
        PeriodicTask("hourly_video_update", SCHEDULE_HOURLY_MINUTE, hourly_video_update),
        PeriodicTask("hourly_user_feed_update", SCHEDULE_USER_FEED_MINUTE, hourly_user_feed_update),
        DailyTask("daily_keyword_refresh", SCHEDULE_KEYWORD_REFRESH_HOUR, 0, daily_keyword_refresh),
        DailyTask("daily_featured_settlement", SCHEDULE_SETTLEMENT_HOUR, 0, daily_featured_settlement),
    ]

    now = datetime.now()
    for task in tasks:
        saved = state.get(task.name) or {}
        if isinstance(task, PeriodicTask):
            task.init(now, _parse_datetime(saved.get("last_run")))
        else:
            task.init(now, _parse_date(saved.get("last_run")))

    safe_print("=" * 60)
    safe_print(f"[{datetime.now().isoformat()}] Starting SCHEDULER (long-running)...")
    safe_print("=" * 60)
    safe_print("\nSchedule:")
    safe_print(f"  - hourly_video_update:     every hour at :{SCHEDULE_HOURLY_MINUTE:02d}")
    safe_print(f"  - hourly_user_feed_update: every hour at :{SCHEDULE_USER_FEED_MINUTE:02d}")
    safe_print(f"  - daily_keyword_refresh:   daily at {SCHEDULE_KEYWORD_REFRESH_HOUR:02d}:00")
    safe_print(f"  - daily_featured_settlement: daily at {SCHEDULE_SETTLEMENT_HOUR:02d}:00")
    safe_print("\nNext runs:")
    for task in tasks:
        safe_print(f"  - {task.name}: {task.next_due.strftime('%Y-%m-%d %H:%M:%S')}")
    safe_print("=" * 60)

    while True:
        for task in tasks:
            # 每个任务都取一次当前时间：前一个任务可能执行了十几分钟
            now = datetime.now()
            if not task.due(now):
                continue

            planned = task.next_due
            delayed = (now - planned).total_seconds()
            task.mark_run(now)
            safe_print(f"\n[{now.isoformat()}] Trigger: {task.name}")
            if delayed > 60:
                safe_print(f"  (补跑：计划时间 {planned.strftime('%H:%M:%S')}，延迟 {int(delayed)} 秒)")
            try:
                result = task.runner()
                safe_print(f"  Result: {result}")
            except Exception as e:
                safe_print(f"  Error: {e}")

            _save_state({t.name: t.state() for t in tasks})
            safe_print(f"  Next run: {task.next_due.strftime('%Y-%m-%d %H:%M:%S')}")

        # 休眠30秒后再次检查
        time.sleep(30)


def main():
    parser = argparse.ArgumentParser(description="本地爬虫任务运行器")
    parser.add_argument(
        "task_type",
        nargs="?",
        default="scheduler",
        choices=["scheduler", "hourly", "daily"],
        help="任务类型: scheduler(调度器长期运行), hourly(小时级单次), daily(日级单次)"
    )
    args = parser.parse_args()

    if args.task_type == "hourly":
        run_hourly_tasks()
    elif args.task_type == "daily":
        run_daily_tasks()
    else:
        # 默认启动调度器
        run_scheduler()


if __name__ == "__main__":
    main()
