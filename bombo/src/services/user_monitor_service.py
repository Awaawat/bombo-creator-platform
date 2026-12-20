"""
用户自选赛道监控池服务
"""
import json
from datetime import datetime, timedelta
from typing import List, Optional, Generator, Dict, Any, Tuple

from sqlalchemy import text

from src.models.user_monitor_video import UserMonitorVideo, UserVideoStatus
from src.utils.database import get_db_session


class UserMonitorService:
    """用户自选赛道监控池服务类"""

    def add_video(self, video: UserMonitorVideo) -> UserMonitorVideo:
        """
        添加视频到用户监控池
        如果bvid已存在则更新，否则插入
        """
        with get_db_session() as session:
            now = datetime.now()

            # 检查是否已存在
            result = session.execute(
                text("SELECT id FROM user_monitor_pool WHERE bvid = :bvid"),
                {"bvid": video.bvid}
            ).fetchone()

            if result:
                # 已存在，更新数据
                # 以下字段不由本次采集决定，保留原值，避免刷新把状态/增速/基线清零：
                #   status          - 状态由结算任务维护
                #   growth_rate     - 由 update_video_stats() 计算
                #   view_yesterday  - 增速基线，由 update_video_stats() 维护
                #   online_count    - 由 update_online_count() / update_video_stats() 维护
                # max_online_today 只增不减，用 GREATEST 保留历史峰值
                session.execute(
                    text("""
                        UPDATE user_monitor_pool SET
                            title = :title,
                            author = :author,
                            author_mid = :author_mid,
                            channel = :channel,
                            keyword = :keyword,
                            view_today = :view_today,
                            like_count = :like_count,
                            favorite_count = :favorite_count,
                            reply_count = :reply_count,
                            coin_count = :coin_count,
                            share_count = :share_count,
                            danmu_count = :danmu_count,
                            max_online_today = GREATEST(max_online_today, :max_online_today),
                            pubdate = :pubdate,
                            cover_url = :cover_url,
                            duration = :duration,
                            tags = :tags,
                            last_collected = :last_collected,
                            updated_at = :updated_at
                        WHERE bvid = :bvid
                    """),
                    {
                        "bvid": video.bvid,
                        "title": video.title,
                        "author": video.author,
                        "author_mid": video.author_mid,
                        "channel": video.channel,
                        "keyword": video.keyword,
                        "view_today": video.view_today,
                        "like_count": video.like_count,
                        "favorite_count": video.favorite_count,
                        "reply_count": video.reply_count,
                        "coin_count": video.coin_count,
                        "share_count": video.share_count,
                        "danmu_count": video.danmu_count,
                        "max_online_today": video.max_online_today,
                        "pubdate": video.pubdate,
                        "cover_url": video.cover_url,
                        "duration": video.duration or 0,
                        "tags": json.dumps(video.tags) if video.tags else None,
                        "last_collected": now,
                        "updated_at": now,
                    }
                )
                video.id = result[0]
            else:
                # 不存在，插入新记录
                result = session.execute(
                    text("""
                        INSERT INTO user_monitor_pool
                        (bvid, title, author, author_mid, channel, keyword, view_yesterday, view_today,
                         growth_rate, like_count, favorite_count, reply_count, coin_count, share_count,
                         danmu_count, online_count, max_online_today, pubdate, cover_url, duration, tags,
                         status, first_seen, last_collected, created_at, updated_at)
                        VALUES
                        (:bvid, :title, :author, :author_mid, :channel, :keyword, :view_yesterday, :view_today,
                         :growth_rate, :like_count, :favorite_count, :reply_count, :coin_count, :share_count,
                         :danmu_count, :online_count, :max_online_today, :pubdate, :cover_url, :duration, :tags,
                         :status, :first_seen, :last_collected, :created_at, :updated_at)
                        RETURNING id
                    """),
                    {
                        "bvid": video.bvid,
                        "title": video.title,
                        "author": video.author,
                        "author_mid": video.author_mid,
                        "channel": video.channel,
                        "keyword": video.keyword,
                        "view_yesterday": video.view_yesterday,
                        "view_today": video.view_today,
                        "growth_rate": video.growth_rate,
                        "like_count": video.like_count,
                        "favorite_count": video.favorite_count,
                        "reply_count": video.reply_count,
                        "coin_count": video.coin_count,
                        "share_count": video.share_count,
                        "danmu_count": video.danmu_count,
                        "online_count": video.online_count,
                        "max_online_today": video.max_online_today,
                        "pubdate": video.pubdate,
                        "cover_url": video.cover_url,
                        "duration": video.duration or 0,
                        "tags": json.dumps(video.tags) if video.tags else None,
                        "status": video.status.value if isinstance(video.status, UserVideoStatus) else video.status,
                        "first_seen": now,
                        "last_collected": now,
                        "created_at": now,
                        "updated_at": now,
                    }
                )
                video.id = result.fetchone()[0]

            return video

    def get_video_by_bvid(self, bvid: str) -> Optional[UserMonitorVideo]:
        """根据bvid获取视频"""
        with get_db_session() as session:
            result = session.execute(
                text("SELECT * FROM user_monitor_pool WHERE bvid = :bvid"),
                {"bvid": bvid}
            ).fetchone()

            if not result:
                return None

            row = result._asdict()
            return self._row_to_video(row)

    def video_exists(self, bvid: str) -> bool:
        """检查视频是否存在"""
        with get_db_session() as session:
            result = session.execute(
                text("SELECT 1 FROM user_monitor_pool WHERE bvid = :bvid"),
                {"bvid": bvid}
            ).fetchone()
            return result is not None

    def iter_videos_by_status(
        self,
        status: str,
        limit: int = 1000,
        batch_size: int = 100
    ) -> Generator[UserMonitorVideo, None, None]:
        """按状态迭代视频（流式）"""
        offset = 0
        while True:
            with get_db_session() as session:
                results = session.execute(
                    text("""
                        SELECT * FROM user_monitor_pool
                        WHERE status = :status
                        ORDER BY id
                        LIMIT :limit OFFSET :offset
                    """),
                    {"status": status, "limit": batch_size, "offset": offset}
                ).fetchall()

                if not results:
                    break

                for row in results:
                    yield self._row_to_video(row._asdict())

                if len(results) < batch_size:
                    break

                offset += batch_size
                if offset >= limit:
                    break

    def iter_videos_by_keyword(
        self,
        keyword: str,
        limit: int = 1000,
        batch_size: int = 100
    ) -> Generator[UserMonitorVideo, None, None]:
        """按关键词迭代视频（流式）"""
        offset = 0
        while True:
            with get_db_session() as session:
                results = session.execute(
                    text("""
                        SELECT * FROM user_monitor_pool
                        WHERE keyword = :keyword
                        ORDER BY id
                        LIMIT :limit OFFSET :offset
                    """),
                    {"keyword": keyword, "limit": batch_size, "offset": offset}
                ).fetchall()

                if not results:
                    break

                for row in results:
                    yield self._row_to_video(row._asdict())

                if len(results) < batch_size:
                    break

                offset += batch_size
                if offset >= limit:
                    break

    def iter_all_monitoring_videos(
        self,
        limit: int = 10000,
        batch_size: int = 100
    ) -> Generator[UserMonitorVideo, None, None]:
        """迭代所有监控中的视频（流式）"""
        offset = 0
        while True:
            with get_db_session() as session:
                results = session.execute(
                    text("""
                        SELECT * FROM user_monitor_pool
                        WHERE status IN ('monitoring', 'featured')
                        ORDER BY id
                        LIMIT :limit OFFSET :offset
                    """),
                    {"limit": batch_size, "offset": offset}
                ).fetchall()

                if not results:
                    break

                for row in results:
                    yield self._row_to_video(row._asdict())

                if len(results) < batch_size:
                    break

                offset += batch_size
                if offset >= limit:
                    break

    # ---------------- 24 小时窗口快照 ----------------

    SNAPSHOT_WINDOW_HOURS = 24      # 判定窗口：24 小时
    SNAPSHOT_TOLERANCE_HOURS = 2    # 快照容错：窗口起点前最多回退 2 小时

    @staticmethod
    def align_to_hour(moment: datetime) -> datetime:
        """对齐到整点（分钟/秒/微秒归零）

        快照的 captured_at 必须整点对齐，否则窗口查找（now-24h 对齐整点）
        永远匹配不到任何快照。
        """
        return moment.replace(minute=0, second=0, microsecond=0)

    def save_snapshot(
        self,
        bvid: str,
        keyword: str,
        view_count: int,
        like_count: int = 0,
        favorite_count: int = 0,
        reply_count: int = 0,
        online_count: int = 0,
        captured_at: Optional[datetime] = None,
    ) -> bool:
        """写入小时级快照（幂等：同 bvid + 同整点覆盖写）"""
        moment = self.align_to_hour(captured_at or datetime.now())
        with get_db_session() as session:
            session.execute(
                text("""
                    INSERT INTO user_monitor_snapshot
                    (bvid, keyword, view_count, like_count, favorite_count, reply_count, online_count, captured_at)
                    VALUES
                    (:bvid, :keyword, :view_count, :like_count, :favorite_count, :reply_count, :online_count, :captured_at)
                    ON CONFLICT (bvid, captured_at) DO UPDATE SET
                        view_count = EXCLUDED.view_count,
                        like_count = EXCLUDED.like_count,
                        favorite_count = EXCLUDED.favorite_count,
                        reply_count = EXCLUDED.reply_count,
                        online_count = EXCLUDED.online_count
                """),
                {
                    "bvid": bvid,
                    "keyword": keyword or "",
                    "view_count": view_count,
                    "like_count": like_count,
                    "favorite_count": favorite_count,
                    "reply_count": reply_count,
                    "online_count": online_count,
                    "captured_at": moment,
                }
            )
        return True

    def get_window_snapshot(
        self,
        bvid: str,
        current_time: datetime,
        window_hours: int = SNAPSHOT_WINDOW_HOURS,
        tolerance_hours: int = SNAPSHOT_TOLERANCE_HOURS,
    ) -> Optional[Dict[str, Any]]:
        """获取窗口起点处的快照（单条）

        查找策略：取 captured_at <= 窗口起点 的最新一条快照，
        且与窗口起点的偏差不超过 tolerance_hours（默认 2 小时）。
        偏差值写入返回值 offset_hours，由调用方记录日志。
        """
        window_start = self.align_to_hour(current_time - timedelta(hours=window_hours))
        min_time = window_start - timedelta(hours=tolerance_hours)

        with get_db_session() as session:
            row = session.execute(
                text("""
                    SELECT captured_at, view_count, like_count, favorite_count, reply_count, online_count
                    FROM user_monitor_snapshot
                    WHERE bvid = :bvid
                      AND captured_at <= :window_start
                      AND captured_at >= :min_time
                    ORDER BY captured_at DESC
                    LIMIT 1
                """),
                {
                    "bvid": bvid,
                    "window_start": window_start,
                    "min_time": min_time,
                }
            ).fetchone()

        if not row:
            return None

        return {
            "bvid": bvid,
            "captured_at": row[0],
            "view_count": row[1],
            "like_count": row[2],
            "favorite_count": row[3],
            "reply_count": row[4],
            "online_count": row[5],
            "offset_hours": round((window_start - row[0]).total_seconds() / 3600, 2),
            "is_exact": row[0] == window_start,
        }

    def get_window_snapshots_bulk(
        self,
        bvids: List[str],
        current_time: datetime,
        window_hours: int = SNAPSHOT_WINDOW_HOURS,
        tolerance_hours: int = SNAPSHOT_TOLERANCE_HOURS,
    ) -> Dict[str, Dict[str, Any]]:
        """批量获取窗口快照，返回 {bvid: 快照信息}"""
        if not bvids:
            return {}

        window_start = self.align_to_hour(current_time - timedelta(hours=window_hours))
        min_time = window_start - timedelta(hours=tolerance_hours)

        with get_db_session() as session:
            rows = session.execute(
                text("""
                    SELECT DISTINCT ON (bvid)
                        bvid, captured_at, view_count, like_count, favorite_count, reply_count, online_count
                    FROM user_monitor_snapshot
                    WHERE bvid = ANY(:bvids)
                      AND captured_at <= :window_start
                      AND captured_at >= :min_time
                    ORDER BY bvid, captured_at DESC
                """),
                {
                    "bvids": list(bvids),
                    "window_start": window_start,
                    "min_time": min_time,
                }
            ).fetchall()

        snapshots: Dict[str, Dict[str, Any]] = {}
        for row in rows:
            snapshots[row[0]] = {
                "bvid": row[0],
                "captured_at": row[1],
                "view_count": row[2],
                "like_count": row[3],
                "favorite_count": row[4],
                "reply_count": row[5],
                "online_count": row[6],
                "offset_hours": round((window_start - row[1]).total_seconds() / 3600, 2),
                "is_exact": row[1] == window_start,
            }
        return snapshots

    @staticmethod
    def calculate_window_growth(
        current_view_count: int,
        view_window_ago: Optional[int],
    ) -> Tuple[Optional[int], Optional[float]]:
        """根据窗口起点播放量计算 (增量, 增速百分比)

        无有效基线（基线为空或为 0）时返回 (None, None)，表示"无窗口"。
        """
        if not view_window_ago or view_window_ago <= 0:
            return None, None
        increment = current_view_count - view_window_ago
        growth_rate = round(increment / view_window_ago * 100, 4)
        return increment, growth_rate

    def update_video_stats(
        self,
        bvid: str,
        view_today: int,
        like_count: int = 0,
        favorite_count: int = 0,
        reply_count: int = 0,
        coin_count: int = 0,
        share_count: int = 0,
        danmu_count: int = 0,
        online_count: int = 0
    ) -> bool:
        """更新视频统计数据

        注意：view_yesterday / growth_rate 不在此处维护。
        它们是"24 小时窗口"口径的基线与增速，由 batch_update_window_growth()
        依据快照表统一回写，此处再覆盖会把基线滚动成"1 小时前"（历史 bug）。
        """
        with get_db_session() as session:
            now = datetime.now()
            session.execute(
                text("""
                    UPDATE user_monitor_pool SET
                        view_today = :view_today,
                        like_count = :like_count,
                        favorite_count = :favorite_count,
                        reply_count = :reply_count,
                        coin_count = :coin_count,
                        share_count = :share_count,
                        danmu_count = :danmu_count,
                        online_count = :online_count,
                        last_collected = :last_collected,
                        updated_at = :updated_at
                    WHERE bvid = :bvid
                """),
                {
                    "bvid": bvid,
                    "view_today": view_today,
                    "like_count": like_count,
                    "favorite_count": favorite_count,
                    "reply_count": reply_count,
                    "coin_count": coin_count,
                    "share_count": share_count,
                    "danmu_count": danmu_count,
                    "online_count": online_count,
                    "last_collected": now,
                    "updated_at": now,
                }
            )
            return True

    def batch_update_window_growth(
        self,
        bvids: List[str],
        current_time: datetime,
        window_hours: int = SNAPSHOT_WINDOW_HOURS,
        tolerance_hours: int = SNAPSHOT_TOLERANCE_HOURS,
    ) -> Dict[str, Any]:
        """按 24 小时窗口批量回写 view_yesterday 与 growth_rate

        - view_yesterday = 窗口起点快照的播放量（24 小时前的播放量）
        - growth_rate    = (view_today - view_yesterday) / view_yesterday * 100
        - 无窗口快照的视频保持原值不动（不写 0）：把"无基线"写成 0 会让前端
          把"没有 24 小时数据"误显示成"增速 0%"。
        """
        stats = {
            "total": len(bvids),
            "window_found": 0,
            "updated": 0,
            "no_window": 0,
            "offset_exact": 0,
            "offset_fallback": 0,
            "max_offset_hours": 0.0,
        }
        if not bvids:
            return stats

        snapshots = self.get_window_snapshots_bulk(bvids, current_time, window_hours, tolerance_hours)
        stats["window_found"] = len(snapshots)
        stats["no_window"] = len(bvids) - len(snapshots)

        now = datetime.now()
        rows = []
        for bvid, snap in snapshots.items():
            baseline = snap["view_count"]
            if not baseline or baseline <= 0:
                # 基线为 0 无法计算增速，跳过（保持原值）
                continue
            offset = snap["offset_hours"]
            stats["max_offset_hours"] = max(stats["max_offset_hours"], offset)
            if snap["is_exact"]:
                stats["offset_exact"] += 1
            else:
                stats["offset_fallback"] += 1
            rows.append({
                "bvid": bvid,
                "view_yesterday": baseline,
                "now": now,
            })

        if rows:
            with get_db_session() as session:
                session.execute(
                    text("""
                        UPDATE user_monitor_pool
                        SET view_yesterday = :view_yesterday,
                            growth_rate = CASE WHEN :view_yesterday > 0
                                THEN round((view_today - :view_yesterday)::numeric / :view_yesterday * 100, 4)
                                ELSE NULL END,
                            updated_at = :now
                        WHERE bvid = :bvid
                    """),
                    rows
                )
            stats["updated"] = len(rows)

        return stats

    def update_online_count(self, bvid: str, online_count: int) -> bool:
        """更新实时在线人数"""
        with get_db_session() as session:
            result = session.execute(
                text("""
                    UPDATE user_monitor_pool
                    SET online_count = :online_count,
                        updated_at = :updated_at
                    WHERE bvid = :bvid
                """),
                {"bvid": bvid, "online_count": online_count, "updated_at": datetime.now()}
            )
            return result.rowcount > 0

    def update_max_online_today(self, bvid: str, online_count: int) -> bool:
        """更新当日最大在线人数（只增不减）"""
        with get_db_session() as session:
            result = session.execute(
                text("""
                    UPDATE user_monitor_pool
                    SET max_online_today = GREATEST(max_online_today, :online_count),
                        updated_at = :updated_at
                    WHERE bvid = :bvid
                """),
                {"bvid": bvid, "online_count": online_count, "updated_at": datetime.now()}
            )
            return result.rowcount > 0

    def update_video_status(
        self,
        bvid: str,
        status: UserVideoStatus,
        featured_at: Optional[datetime] = None,
        declined_at: Optional[datetime] = None,
        declined_reason: Optional[str] = None
    ) -> bool:
        """更新视频状态"""
        with get_db_session() as session:
            now = datetime.now()

            # 构建更新字段
            update_fields = "status = :status, updated_at = :updated_at"
            params = {
                "bvid": bvid,
                "status": status.value if isinstance(status, UserVideoStatus) else status,
                "updated_at": now,
            }

            if featured_at:
                update_fields += ", featured_at = :featured_at"
                params["featured_at"] = featured_at

            if declined_at:
                update_fields += ", declined_at = :declined_at"
                params["declined_at"] = declined_at

            if declined_reason:
                update_fields += ", declined_reason = :declined_reason"
                params["declined_reason"] = declined_reason

            result = session.execute(
                text(f"UPDATE user_monitor_pool SET {update_fields} WHERE bvid = :bvid"),
                params
            )
            return result.rowcount > 0

    def batch_update_declined(self, bvids: List[str], reason: str) -> int:
        """批量标记视频为衰退"""
        if not bvids:
            return 0

        now = datetime.now()
        with get_db_session() as session:
            result = session.execute(
                text("""
                    UPDATE user_monitor_pool SET
                        status = 'declined',
                        declined_at = :declined_at,
                        declined_reason = :reason,
                        updated_at = :updated_at
                    WHERE bvid = ANY(:bvids) AND status = 'monitoring'
                """),
                {"bvids": bvids, "declined_at": now, "reason": reason, "updated_at": now}
            )
            return result.rowcount

    def reset_daily_max_online(self) -> int:
        """重置每日最大在线人数"""
        with get_db_session() as session:
            result = session.execute(
                text("UPDATE user_monitor_pool SET max_online_today = 0 WHERE max_online_today > 0")
            )
            return result.rowcount

    def delete_expired_snapshots(self, retention_days: int = 30) -> int:
        """删除过期快照（保留期外的行）

        快照按小时写入，约 500 视频 × 24 = 1.2 万行/天，
        不清理会无限增长。保留期需 >= 判定窗口(24h) + 采集容错。
        """
        cutoff = datetime.now() - timedelta(days=retention_days)
        with get_db_session() as session:
            result = session.execute(
                text("DELETE FROM user_monitor_snapshot WHERE captured_at < :cutoff"),
                {"cutoff": cutoff}
            )
            return result.rowcount

    def get_videos_by_keyword_and_status(
        self,
        keyword: str,
        status: Optional[str] = None,
        limit: int = 100,
        offset: int = 0
    ) -> List[UserMonitorVideo]:
        """获取指定关键词和状态的视频列表"""
        with get_db_session() as session:
            if status:
                results = session.execute(
                    text("""
                        SELECT * FROM user_monitor_pool
                        WHERE keyword = :keyword AND status = :status
                        ORDER BY max_online_today DESC
                        LIMIT :limit OFFSET :offset
                    """),
                    {"keyword": keyword, "status": status, "limit": limit, "offset": offset}
                ).fetchall()
            else:
                results = session.execute(
                    text("""
                        SELECT * FROM user_monitor_pool
                        WHERE keyword = :keyword
                        ORDER BY max_online_today DESC
                        LIMIT :limit OFFSET :offset
                    """),
                    {"keyword": keyword, "limit": limit, "offset": offset}
                ).fetchall()

            return [self._row_to_video(row._asdict()) for row in results]

    def count_videos_by_keyword(self, keyword: str, include_declined: bool = False) -> int:
        """统计关键词下的视频数量"""
        with get_db_session() as session:
            if include_declined:
                result = session.execute(
                    text("SELECT COUNT(*) FROM user_monitor_pool WHERE keyword = :keyword"),
                    {"keyword": keyword}
                ).fetchone()
            else:
                result = session.execute(
                    text("SELECT COUNT(*) FROM user_monitor_pool WHERE keyword = :keyword AND status != 'declined'"),
                    {"keyword": keyword}
                ).fetchone()
            return result[0] if result else 0

    def count_videos_by_status(self, status: str) -> int:
        """按状态统计视频数量"""
        with get_db_session() as session:
            result = session.execute(
                text("SELECT COUNT(*) FROM user_monitor_pool WHERE status = :status"),
                {"status": status}
            ).fetchone()
            return result[0] if result else 0

    def _row_to_video(self, row: Dict[str, Any]) -> UserMonitorVideo:
        """将数据库行转换为UserMonitorVideo对象"""
        tags = row.get("tags")
        if tags and isinstance(tags, str):
            try:
                tags = json.loads(tags)
            except json.JSONDecodeError:
                tags = None

        status = row.get("status", "monitoring")
        if isinstance(status, str):
            status = UserVideoStatus(status)

        pubdate = row.get("pubdate")
        first_seen = row.get("first_seen")
        last_collected = row.get("last_collected")
        featured_at = row.get("featured_at")
        declined_at = row.get("declined_at")
        created_at = row.get("created_at")
        updated_at = row.get("updated_at")

        return UserMonitorVideo(
            id=row.get("id"),
            bvid=row.get("bvid", ""),
            title=row.get("title", ""),
            author=row.get("author", ""),
            author_mid=row.get("author_mid"),
            channel=row.get("channel", "其他"),
            keyword=row.get("keyword", ""),
            view_yesterday=row.get("view_yesterday"),
            view_today=row.get("view_today", 0),
            growth_rate=(float(row["growth_rate"]) if row.get("growth_rate") is not None else None),
            like_count=row.get("like_count", 0),
            favorite_count=row.get("favorite_count", 0),
            reply_count=row.get("reply_count", 0),
            coin_count=row.get("coin_count", 0),
            share_count=row.get("share_count", 0),
            danmu_count=row.get("danmu_count", 0),
            online_count=row.get("online_count", 0),
            max_online_today=row.get("max_online_today", 0),
            pubdate=pubdate,
            cover_url=row.get("cover_url"),
            duration=row.get("duration", 0),
            tags=tags,
            status=status,
            first_seen=first_seen,
            last_collected=last_collected,
            featured_at=featured_at,
            declined_at=declined_at,
            declined_reason=row.get("declined_reason"),
            created_at=created_at,
            updated_at=updated_at,
        )
