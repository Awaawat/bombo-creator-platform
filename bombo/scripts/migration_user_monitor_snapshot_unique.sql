-- 用户监控池快照表：增加 (bvid, captured_at) 唯一约束
-- 背景：小时级任务写快照时需要幂等，重跑不能产生重复行
-- 依赖：captured_at 写入必须对齐整点（minute=0, second=0, microsecond=0）
--
-- 【一次性迁移脚本】执行后不应再作为日常维护脚本使用
-- 日常维护只保留按 captured_at 过期删除的清理逻辑（见 daily 任务的 snapshot 清理）

-- Step 1: 删除重复行（同 bvid + 同 captured_at 只保留 id 最大的一条）
DELETE FROM user_monitor_snapshot a
USING user_monitor_snapshot b
WHERE a.bvid = b.bvid
  AND a.captured_at = b.captured_at
  AND a.id < b.id;

-- Step 2: 增加唯一约束（已存在则跳过）
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'uq_user_monitor_snapshot_bvid_time'
          AND conrelid = 'user_monitor_snapshot'::regclass
    ) THEN
        ALTER TABLE user_monitor_snapshot
            ADD CONSTRAINT uq_user_monitor_snapshot_bvid_time UNIQUE (bvid, captured_at);
    END IF;
END $$;

-- Step 3: 索引优化（按 bvid + 时间点查窗口快照）
CREATE INDEX IF NOT EXISTS idx_user_monitor_snapshot_bvid_time
    ON user_monitor_snapshot(bvid, captured_at DESC);
