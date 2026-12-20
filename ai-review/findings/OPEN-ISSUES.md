# BOMBO 未解决问题清单

**最后更新**: 2026-12-21（P0-A 已修复，P0-B 实施中）
**来源**: `bombo-friend/BOMBO-PROJECT-STATUS-FOR-GPT6.md`（Round 3 全项目调查）+ GPT-6 审查回复（Round 1）
**在线版本**: https://github.com/Awaawat/bombo-creator-platform/tree/main/ai-review/findings

优先级定义：
- **P0** 阻断核心能力或存在数据正确性/安全风险
- **P1** 严重削弱产品价值或生产可用性
- **P2** 质量 / 可维护性 / 体验问题
- **P3** 改进建议

状态定义：`OPEN` 未修复 · `FIXED` 已修复 · `IN-PROGRESS` 进行中 · `DEFERRED` 已接受推迟

---

## P0 — 阻断级

| ID | 问题 | 状态 | 证据 / 位置 |
|----|------|------|-------------|
| **P0-A** | `creator_content_scores` 无生产写入路径 → 正向案例恒空、0.25 奖励权重恒缺席 | `FIXED` | 提交 `a8e69c3`；新增 `POST /api/creator/publications/{id}/feedback-scores`；verifier 由 405 失败转为全绿；pytest 180 → 190 |
| **P0-B** | 公开 API 不传 `semantic_similarity` → 对照案例结构性不可达 | `IN-PROGRESS` | 路由 `creator_router.py:869` 调用 `retrieve_account_case_package` 时漏传 `semantic_similarity` / `diversity_groups`；全仓库除服务自身外零命中相似度实现。修复方案：候选组装阶段算确定性关键词/主题相似度（不引入 pgvector） |
| **P0-3** | T10.6 策略包接入文案生成完全未开始 | `OPEN` | 微任务包 26 个子任务已完成 17 个；T10.6.1–T10.6.8 全未开始 |
| **P0-4** | 全新环境建不出 creator 表 | `OPEN` | `migration_creator_*.sql` 未纳入 `init_db.sql`，`deploy.sh` 不执行迁移 |

---

## P1 — 生产可用性

| ID | 问题 | 状态 | 备注 |
|----|------|------|------|
| **P1-C** | `retrieval_limit` 在角色分类前截断 → 角色资源竞争，edit_pair 被饿死 | `OPEN` | `retrieve_account_cases` 先全局截断再 `select_case_roles` |
| **P1-D** | 多评分窗口 / 多 scoring_version 被重复计入奖励均值 | `OPEN` | `creator_feedback_learning.py` 评分聚合逻辑 |
| **P1-1** | 令牌可预测，非 `secrets.token_urlsafe(32)` | `OPEN` | `SECRET_KEY` 缺失时未启动失败 |
| **P1-2** | 会话在内存，多副本不一致，不可吊销 | `OPEN` | 建议迁 DB/Redis |
| **P1-3** | 全局异常处理器回显内部细节 | `OPEN` | 建议固定文案 + request id |
| **P1-4** | CORS 全开 | `OPEN` | 建议按环境白名单 |
| **P1-5** | 无 TLS / 无 HSTS | `OPEN` | 或明确记录 TLS 在上游终止 |
| **P1-6** | CI 是 `echo` 不是真测试 | `OPEN` | 需跑 pytest + node verifier + 前端 jest + agent test |
| **P1-7** | `deploy.sh` 不执行迁移 | `OPEN` | 需带版本表防重复 |
| **P1-8** | 无数据库备份与恢复演练 | `OPEN` | |
| **P1-9** | 角色配额切分（同 P1-C） | `OPEN` | |
| **P1-10** | 奖励归约：每指标只取一条代表评分 | `OPEN` | 固定窗口与 scoring_version 规则 |
| **P1-11** | `role_policy` 422 无示例 JSON；README 缺参数说明 | `OPEN` | 见 P0-B 契约层部分 |
| **P1-12** | `creator_feedback_learning.py` 过长（2237 行）职责不清 | `OPEN` | 建议拆分评分/快照/检索 |
| **P1-13** | 双仓分裂：外层 Pi 仓库跟踪 `bombo-friend/` 内部文件 | `OPEN` | 建议 submodule 或单一事实来源 |
| **P1-14** | 前端无案例检索展示、无策略包预览 | `OPEN` | |

---

## P2 / P3 — 工程质量

| ID | 问题 | 状态 |
|----|------|------|
| **P2-E** | 多条 SELECT 之间无一致性快照（REPEATABLE READ 未启用） | `OPEN` |
| **P2-F** | `diversity_groups` 恒为 None → 多样性分组退化为 case_type（2 组） | `OPEN` |
| **P3-G** | `retrieve_account_cases()` 返回体含 `user_id` / `account_id` | `OPEN`（组包层已过滤，当前无泄漏路径） |
| **P3-1** | 遗留 B 站系统测试腐化：全量后端 2 收集错误 + 24 失败 | `OPEN`（非 Task 10 范围） |
| **P3-2** | `monitor_pool_service.py:201` 的 `IndexError` | `OPEN` |
| **P3-3** | `verify/tmp-*.mjs` 遗留文件未清理 | `OPEN` |
| **P3-4** | `docs/superpowers/` 留在外层仓库，内层 README 引用不便 | `OPEN` |
| **P3-5** | edit_pair 新鲜度口径需明确（已随 P0 修复用 `draft_version_created_at`，口径待产品确认） | `OPEN` |
| **P2-x** | Agent 缺重试 / 成本预算 / Prompt 版本化 / 结构化日志 | `OPEN` |

---

## 已修复

| ID | 问题 | 状态 | 修复提交 | 验证 |
|----|------|------|----------|------|
| **P0-1 (旧)** | 评分查询未按 as-of 过滤 | `FIXED` | `77641a3` | `test_future_scores_excluded_from_as_of_retrieval` 等 4 个新测试 |
| **P0-2 (旧)** | user_edit freshness 恒缺失 | `FIXED` | `77641a3` | `test_user_edit_case_uses_draft_version_created_at` 等 3 个新测试 |
| **P0-3 (旧)** | 未来草稿版本进入历史检索 | `FIXED` | `77641a3` | `test_future_draft_versions_excluded_from_historical_retrieval` 等 3 个新测试 |
| **P0-A (新)** | `creator_content_scores` 无生产写入路径 | `FIXED` | `a8e69c3` | `test_score_write_api_*` 等 10 个新测试；`node verify/creator.mjs` 全绿 |
| **Minor-2 (旧)** | `min`/`max` 未校验 | `FIXED` | — | API 与 Service 双层校验 |
| — | SQL 注入、账号隔离、Agent 鉴权、凭据加密 | `FIXED`（审查通过） | — | 全仓库 SQL 参数绑定；查询绑定 user_id + account_id |

---

## 推进顺序（依赖图）

```mermaid
flowchart TD
    A["P0-A 评分落库<br/>让 verifier 全绿"] --> B["P0-B 相似度来源"]
    B --> C["P1-C 角色配额切分"]
    C --> D["P0-3 T10.6 案例进生成"]
    D --> E["P1-14 前端展示"]
    A --> F["P1-6 CI 真实闸门"]
    F --> G["P1-7 部署执行迁移"]
    G --> H["P0-4 全新环境建表"]
    I["P1-1 / P1-3 / P1-4<br/>令牌·异常·CORS"] --> J["内测发布"]
    F --> J
    D --> J
    H --> J
    J --> K["P1-5 TLS · P1-8 备份<br/>→ 公开 MVP"]
```

**关键路径**：P0-A → P0-B → P1-C → P0-3，约 8–12 人日。
**内测版**：加上 P1-1/3/4/6/7 与 P0-4，约 15–20 人日。

---

## 最容易被忽略但必须做的

以下三项与 Task 10 无关，但决定"代码写完了能不能上线"：

1. **CI 真实闸门**（P1-6）—— 现在测试等于没跑，坏了也挡不住合并
2. **部署执行迁移**（P1-7 + P0-4）—— 否则新环境没有表，服务直接起不来
3. **随机令牌 + SECRET_KEY 缺失即启动失败**（P1-1）—— 现在会话可伪造
