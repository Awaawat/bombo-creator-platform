"""
用户自选赛道：一次性语义重置脚本（24 小时窗口口径上线前执行）

背景：
  改造前 view_yesterday / growth_rate 是"1 小时滚动"口径（每小时把基线覆盖成
  上一次采集值），与新的 24 小时窗口口径不一致。本脚本把它们清空，交给新的
  窗口逻辑重新填充；同时把旧口径判定的 declined 视频恢复为 monitoring 重判。

安全设计：
  1. 先导出受影响行到 JSON 文件（bvid / status / view_yesterday / growth_rate /
     view_today / first_seen / declined_at / declined_reason），用于回滚；
  2. 默认 dry-run，只打印将要执行的变更，不落库；
  3. --apply 才真正执行，且整批操作放在一个事务里；
  4. --restore <导出文件> 可按导出内容逐行还原。

用法：
  python scripts/reset_user_monitor_semantics.py --export backup.json          # 只导出，不写库
  python scripts/reset_user_monitor_semantics.py --apply --reset-baseline      # 只清空基线/增速
  python scripts/reset_user_monitor_semantics.py --apply --restore-declined    # 只恢复 declined
  python scripts/reset_user_monitor_semantics.py --apply                       # 两项都做
  python scripts/reset_user_monitor_semantics.py --restore backup.json         # 按导出回滚
"""
import argparse
import json
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, List

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.utils.database import Database  # noqa: E402


EXPORT_FIELDS = (
    "bvid", "status", "view_yesterday", "growth_rate", "view_today",
    "first_seen", "declined_at", "declined_reason",
)


def export_rows(session) -> List[Dict[str, Any]]:
    """导出待重置的行（用于回滚）"""
    rows = session.execute(
        text("""
            SELECT bvid, status, view_yesterday, growth_rate, view_today,
                   first_seen, declined_at, declined_reason
            FROM user_monitor_pool
            ORDER BY bvid
        """)
    ).fetchall()
    exported = []
    for row in rows:
        item = {}
        for idx, name in enumerate(EXPORT_FIELDS):
            value = row[idx]
            if isinstance(value, datetime):
                value = value.isoformat()
            elif isinstance(value, Decimal):
                value = float(value)
            item[name] = value
        exported.append(item)
    return exported


def write_export(path: Path, rows: List[Dict[str, Any]]) -> None:
    payload = {
        "exported_at": datetime.now().isoformat(),
        "count": len(rows),
        "rows": rows,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[export] {len(rows)} rows -> {path}")

    by_status: Dict[str, int] = {}
    for r in rows:
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
    print(f"[export] status breakdown: {by_status}")
    non_null_vy = sum(1 for r in rows if r["view_yesterday"] is not None)
    print(f"[export] rows with non-null view_yesterday: {non_null_vy}")


def print_pool_state(session) -> None:
    """打印库现状（用于确认脚本确实没有改动数据）"""
    rows = session.execute(
        text("SELECT status, COUNT(*) FROM user_monitor_pool GROUP BY status ORDER BY status")
    ).fetchall()
    total = session.execute(text("SELECT COUNT(*) FROM user_monitor_pool")).fetchone()[0]
    non_null_vy = session.execute(
        text("SELECT COUNT(*) FROM user_monitor_pool WHERE view_yesterday IS NOT NULL")
    ).fetchone()[0]
    non_null_gr = session.execute(
        text("SELECT COUNT(*) FROM user_monitor_pool WHERE growth_rate IS NOT NULL")
    ).fetchone()[0]
    print(f"[pool-state] total={total}, by_status={dict(rows)}, "
          f"view_yesterday not null={non_null_vy}, growth_rate not null={non_null_gr}")


def do_apply(session, export_path: Path, reset_baseline: bool, restore_declined: bool) -> None:
    """执行重置（单事务）"""
    rows = export_rows(session)
    write_export(export_path, rows)

    if reset_baseline:
        # 清空基线与增速：置 NULL 表示"无 24 小时窗口基线"，而不是"增速 0%"
        result = session.execute(
            text("""
                UPDATE user_monitor_pool
                SET view_yesterday = NULL,
                    growth_rate = NULL,
                    updated_at = :now
            """),
            {"now": datetime.now()}
        )
        print(f"[apply] reset view_yesterday/growth_rate for {result.rowcount} rows")
    else:
        print("[apply] skip reset baseline (--reset-baseline not given)")

    if restore_declined:
        # 旧口径判定的 declined 恢复为 monitoring，等待新口径重判
        result = session.execute(
            text("""
                UPDATE user_monitor_pool
                SET status = 'monitoring',
                    declined_at = NULL,
                    declined_reason = NULL,
                    updated_at = :now
                WHERE status = 'declined'
            """),
            {"now": datetime.now()}
        )
        print(f"[apply] restored {result.rowcount} declined videos to monitoring")
    else:
        print("[apply] skip restore declined (--restore-declined not given)")

    print("[apply] done (transaction will commit)")


def do_restore(session, export_path: Path) -> None:
    """按导出文件逐行还原"""
    payload = json.loads(export_path.read_text(encoding="utf-8"))
    rows = payload["rows"]
    restore_rows = [
        {
            "bvid": r["bvid"],
            "status": r["status"],
            "view_yesterday": r["view_yesterday"],
            "growth_rate": r["growth_rate"],
            "declined_at": r["declined_at"],
            "declined_reason": r["declined_reason"],
            "now": datetime.now(),
        }
        for r in rows
    ]
    session.execute(
        text("""
            UPDATE user_monitor_pool
            SET status = :status,
                view_yesterday = :view_yesterday,
                growth_rate = :growth_rate,
                declined_at = :declined_at,
                declined_reason = :declined_reason,
                updated_at = :now
            WHERE bvid = :bvid
        """),
        restore_rows
    )
    print(f"[restore] restored {len(restore_rows)} rows from {export_path}")


def main() -> int:
    parser = argparse.ArgumentParser(description="用户监控池语义重置（24h 窗口口径上线前）")
    parser.add_argument("--export", type=Path, default=Path("backup_user_monitor_semantics.json"),
                        help="导出文件路径（回滚依据）")
    parser.add_argument("--apply", action="store_true", help="真正执行（默认只导出，不写库）")
    parser.add_argument("--reset-baseline", action="store_true",
                        help="清空 view_yesterday / growth_rate")
    parser.add_argument("--restore-declined", action="store_true",
                        help="把 declined 恢复为 monitoring")
    parser.add_argument("--restore", type=Path, default=None, help="按导出文件回滚")
    args = parser.parse_args()

    engine = Database.get_engine()

    if args.restore:
        with engine.begin() as conn:
            do_restore(conn, args.restore)
        return 0

    if not args.apply:
        # 预览模式：只导出 + 打印将要发生什么，不写库
        with engine.connect() as conn:
            rows = export_rows(conn)
        write_export(args.export, rows)
        declined = sum(1 for r in rows if r["status"] == "declined")
        non_null_vy = sum(1 for r in rows if r["view_yesterday"] is not None)
        print(f"[dry-run] would reset view_yesterday/growth_rate for {len(rows)} rows "
              f"(non-null view_yesterday: {non_null_vy})")
        print(f"[dry-run] would restore {declined} declined videos to monitoring")
        print("[dry-run] 只导出，未 UPDATE：库中数据未被修改。")
        with engine.connect() as conn:
            print_pool_state(conn)
        print("[dry-run] nothing was written. Re-run with --apply to execute.")
        return 0

    reset_baseline = args.reset_baseline
    restore_declined = args.restore_declined
    if not reset_baseline and not restore_declined:
        reset_baseline = True
        restore_declined = True
        print("[apply] no operation flag given, default: reset baseline + restore declined")

    with engine.begin() as conn:
        do_apply(conn, args.export, reset_baseline, restore_declined)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
