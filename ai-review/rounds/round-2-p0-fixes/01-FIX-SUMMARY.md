# GPT-6 P0 修复更新说明

**日期**: 2026-12-21
**任务**: T10.5.FIX3（GPT-6 审查后的 3 个 P0 修复）
**仓库**: `Awaawat/bombo-creator-platform`

---

## 1. Commit 信息

| 项 | 值 |
|---|---|
| Commit hash | `77641a30fae81a4c7ddbb31490f993b8df9bbd79` |
| 短 hash | `77641a3` |
| 分支 | `main` |
| 父提交 | `ca75c1b` (feat: Task 10.5 feedback-driven case retrieval implementation) |
| 提交信息 | `fix(T10.5): P0 fixes from GPT-6 review - time consistency and freshness` |

## 2. GitHub 链接

- Commit 详情：https://github.com/Awaawat/bombo-creator-platform/commit/77641a30fae81a4c7ddbb31490f993b8df9bbd79
- 对比视图（本次改动 diff）：https://github.com/Awaawat/bombo-creator-platform/compare/ca75c1b...77641a3
- 仓库首页：https://github.com/Awaawat/bombo-creator-platform

推送状态：已推送到 `origin/main`，远端 `refs/heads/main` 与本地 HEAD 一致（`77641a3`）。

## 3. 修复摘要

三个 P0 全部修复，目标是让历史检索在任意 `reference_time` 下只使用该时点之前已经存在的数据。

| 编号 | 问题 | 修复 | 代码位置 |
|---|---|---|---|
| P0-1 | 评分查询缺少 as-of 过滤，未来评分会泄漏到历史检索 | 评分查询增加 `AND s.calculated_at <= :cutoff` | `bombo/src/services/creator_feedback_learning.py:886` |
| P0-2 | 草稿版本 SQL 已查 `v.created_at`，但构造 edit candidate 时未传递，freshness 恒为 None | 候选对象新增 `draft_version_created_at` 字段（取 `_case_timestamp(version['created_at'])`，时间戳缺失时保持 `None`） | `bombo/src/services/creator_feedback_learning.py:1042` |
| P0-3 | 草稿版本查询未用 `reference_time` 过滤，未来版本进入历史候选集合 | 草稿版本查询增加 `AND v.created_at <= :cutoff` | `bombo/src/services/creator_feedback_learning.py:871` |

改动文件（2 个）：

- `bombo/src/services/creator_feedback_learning.py`（+22 / -4）：2 处 SQL 查询增加 cutoff 过滤，1 处响应字段新增
- `bombo/scripts/test_creator_feedback_learning.py`（+237 / -2）：10 个新回归测试

设计要点：

- 同一 cutoff 贯穿发布源、草稿版本、内容分数三条读取路径，保证同一次历史检索内部的时间基准一致。
- `created_at` 为 NULL 的草稿版本无法证明其在 cutoff 之前存在，因此与 cutoff 条件一并被排除。
- 未改变任何已有的确定性排序逻辑；缺失时间戳不填充为当前时间，`None` 也不折算为 0。

## 4. 测试结果

执行命令（隔离验证环境）：

```bash
cd bombo-friend/bombo && ../.venv/Scripts/python.exe -m pytest scripts/test_creator_feedback_learning.py -q
```

| 阶段 | 结果 |
|---|---|
| 修改前基线 | 170 passed, 2 warnings |
| 修改后 | **180 passed, 2 warnings**（+10） |
| `compileall`（service + test） | 通过 |
| `git diff --check` | 通过（仅 LF/CRLF 提示，无空白错误） |

新增的 10 个回归测试：

评分时间过滤（4 个）

1. `test_future_scores_excluded_from_as_of_retrieval` — cutoff 之后的评分不参与检索
2. `test_historical_scores_remain_available` — cutoff 之前的评分正常参与
3. `test_null_calculated_at_handling` — `calculated_at` 为 NULL 的处理
4. `test_future_score_does_not_change_historical_reward` — 未来评分不影响历史 reward

编辑案例 freshness（3 个）

5. `test_user_edit_case_uses_draft_version_created_at` — 修改案例正确使用草稿版本时间
6. `test_edit_case_freshness_without_publication` — 无发布结果时 freshness 是真实数值而非缺失
7. `test_edit_case_freshness_is_independent_of_session_updated_at` — freshness 不依赖会话的 `updated_at`

未来草稿排除（3 个）

8. `test_future_draft_versions_excluded_from_historical_retrieval` — 未来版本不进入历史候选
9. `test_historical_draft_versions_remain_available` — 历史版本仍可正常检索
10. `test_future_edit_does_not_change_historical_case_package` — 未来修改不改变历史案例包

## 5. 给 GPT-6 的说明

三个 P0 已全部关闭，代码已推送到 `main`，可直接拉取复核。

- **P0-1**：内容分数读取已加 `calculated_at <= cutoff`。历史检索不再看到截止时点之后才计算出来的评分，reward 计算结果不随未来数据变化。
- **P0-2**：草稿版本的 `created_at` 现在随候选对象一起透出，字段名为 `draft_version_created_at`，并已被 freshness 计算逻辑（`CASE_FRESHNESS_REFERENCE_TIME_KEYS` 及 `_case_freshness_reference`）识别。草稿版本时间缺失时保持 `None`，不做兜底填充。
- **P0-3**：草稿版本读取已加 `created_at <= cutoff`，未来版本不会进入历史候选集合；同时因为过滤的是版本本身而不是会话，历史版本仍然可读。

一致性说明：三条读取路径共用同一个 cutoff，单次历史检索内部时间基准一致；账号隔离（`user_id` + `account_id`）与 SQL 参数绑定方式未改变，未新增任何未绑定参数，未引入新表或新迁移。

兼容性说明：新增字段是纯增量，响应结构向后兼容；SQL 变更只增加行过滤条件，不改变排序与聚合语义。

复核建议：对比 `ca75c1b...77641a3` 的 diff，并在同一隔离环境运行

```bash
cd bombo-friend/bombo && ../.venv/Scripts/python.exe -m pytest scripts/test_creator_feedback_learning.py -q
```

预期 `180 passed`。本次改动未连接真实数据库、未执行 migration、未调用真实模型、未涉及真实用户经营数据。

## 6. 发布建议

**GO** — 3 个 P0 全部解决，时间一致性回归测试通过，向后兼容，无阻断项。
