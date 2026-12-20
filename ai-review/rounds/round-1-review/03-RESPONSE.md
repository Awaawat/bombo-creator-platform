# BOMBO Creator Platform — Task 10.5 代码修复与架构改进任务书

## 一、项目背景

GitHub 仓库：

https://github.com/Awaawat/bombo-creator-platform

项目是一个 AI 驱动的社交媒体内容创作平台。

当前重点模块是 Task 10：Feedback-driven Regeneration（反馈驱动的二次生成）。

Task 10.5 已完成初步实现，项目报告显示有 170 个测试通过。

本次任务的目标是根据代码审查结果，修复已知问题、排查新的数据一致性风险，并适度改善架构。

重点文件：

1. README.md
2. REVIEW-CHECKLIST-FOR-GPT6.md
3. T10.5-REVIEW-FINDINGS.md
4. bombo/src/services/creator_feedback_learning.py
5. bombo/src/api/creator_router.py
6. docs/superpowers/specs/2026-12-18-task10-feedback-design.md（如果存在）

重点代码范围：

- creator_feedback_learning.py：735–2230 行
- creator_router.py：774–893 行

注意：以上行号可能因代码变更而偏移，必须以实际源码为准。

---

## 二、总体执行原则

请遵循以下原则：

1. 先完整阅读相关文件和设计文档，再开始修改。
2. 不要仅凭之前的审查报告推断当前代码状态。
3. 逐项验证审查报告指出的问题是否仍然存在。
4. 不要为了代码整洁而进行大规模重构。
5. 优先修复数据正确性和时间一致性问题。
6. 保持现有 API 兼容性，除非有充分理由需要调整。
7. 保持账号隔离和 SQL 参数绑定机制。
8. 不要改变已经正确的确定性排序逻辑。
9. 不要将缺失时间戳自动填充为当前时间。
10. 不要将 None 自动转换为 0。
11. 不要为了通过测试而降低断言标准。
12. 所有修改必须增加对应的回归测试。
13. 不要删除已有测试来解决失败问题。
14. 修改前后均应记录测试结果。
15. 如果发现原审查结论与实际代码不符，以实际代码和设计文档为准，并说明原因。

特别注意：

不要把整个 creator_feedback_learning.py 重写。

尽量采用局部、可验证、向后兼容的修改。

---

## 三、P0：必须优先修复的问题

### P0-1：修复评分查询缺少 as-of 时间过滤

文件：

bombo/src/services/creator_feedback_learning.py

重点位置：

原审查发现评分 SQL 位于约 807–818 行。

当前已发现的风险：

评分查询使用：

- user_id
- account_id
- publication_id

作为过滤条件，但没有：

calculated_at <= cutoff

这会导致历史检索可能读取 reference_time 之后才计算出来的评分。

示例：

- reference_time：2026-12-10
- 历史评分 calculated_at：2026-12-05
- 未来评分 calculated_at：2026-12-15

在 2026-12-10 进行历史检索时，不允许使用 2026-12-15 的评分。

要求：

1. 检查所有评分查询。
2. 对所有参与历史检索的评分增加统一 cutoff 限制。
3. 使用 SQL 参数绑定。
4. 确保 cutoff 与其他候选查询使用同一个 reference_time。
5. 不允许使用 datetime.now() 单独计算不同查询的 cutoff。
6. 保留已有用户和账号隔离条件。

建议 SQL：

```sql
AND s.calculated_at <= :cutoff
```

具体应根据实际 SQL 和 NULL 时间语义调整。

还需要检查评分选择逻辑：

- 同一 publication_id 是否存在多个 metric_name？
- 同一 metric_name 是否存在多个 window_hours？
- 同一 window_hours 是否存在多个 scoring_version？
- 同一评分是否可能被重新计算？
- 多个历史评分应该全部保留还是只取最新有效记录？

不要在未经业务验证的情况下直接对所有评分求平均。

验收标准：

- cutoff 之前的评分可以正常参与计算。
- cutoff 之后的评分绝不参与历史检索。
- 不同 scoring_version 的选择规则明确。
- NULL calculated_at 不会绕过时间限制。
- 增加未来评分后，历史检索结果保持不变。

新增测试建议：

test_future_scores_excluded_from_as_of_retrieval

test_historical_scores_remain_available

test_null_calculated_at_handling

test_future_score_does_not_change_historical_reward

### P0-2：修复用户修改案例 freshness 缺失

文件：

bombo/src/services/creator_feedback_learning.py

重点位置：

约 930–980 行及 995–1056 行。

当前风险：

草稿版本 SQL 已经查询：

```python
v.created_at
```

但在构造 edit_candidates 时，没有将版本创建时间传递到候选对象。

排序逻辑已经支持：

```python
draft_version_created_at
```

因此属于数据组装层缺少字段，而不是需要重新设计整个 freshness 算法。

要求：

在用户修改案例构造过程中，增加：

```python
"draft_version_created_at": version["created_at"]
```

具体类型和转换方式必须与项目已有的时间解析工具保持一致。

同时检查：

1. case_freshness()
2. _retrieval_case_time()
3. _case_timestamp()
4. rank_candidate_cases()
5. 用户修改案例的时间过滤逻辑

确保：

- 用户修改案例可以正确计算 freshness。
- 不关联发布的修改案例也可以获得正确时间。
- 不使用 Session.updated_at 替代具体版本创建时间。
- 不使用 published_at 冒充修改时间。
- 缺失时间仍然保留 None。

验收标准：

- 新修改版本可以正确获得 freshness。
- 较新的修改版本按照既有规则获得相应新鲜度。
- 较旧修改版本不会因为 Session 最近更新而被错误提升。
- NULL 时间不会被伪造。
- 排序结果符合现有 freshness 设计。

新增测试建议：

test_user_edit_case_uses_draft_version_created_at

test_edit_case_freshness_without_publication

test_edit_case_freshness_is_independent_of_session_updated_at

test_missing_edit_timestamp_remains_none

### P0-3：修复未来草稿版本进入历史检索的问题

文件：

bombo/src/services/creator_feedback_learning.py

重点位置：

- Session 查询
- Draft version 查询
- 候选案例组装
- _retrieval_case_time()
- retrieve_account_cases()

当前发现的风险：

用户修改版本的创建时间没有完整参与 as-of 过滤。

当历史检索的 reference_time 为过去某个时间时，未来创建的草稿版本可能进入候选集合。

更严重的是，如果候选没有携带时间字段，后续时间过滤可能无法识别它属于未来数据。

要求：

1. 检查 Session 的时间过滤规则。
2. 检查 Draft version 的时间过滤规则。
3. 检查版本父子关系。
4. 检查候选案例构建时的时间字段传递。
5. 确保历史版本可以保留。
6. 确保未来版本不会进入历史候选集合。

必要时在 SQL 中加入：

```sql
AND v.created_at <= :cutoff
```

但不要简单过滤掉整个 Session。

例如：

一个 Session 在 12 月 1 日创建，12 月 15 日产生新版本。

如果 reference_time 是 12 月 10 日：

- 12 月 1 日已经存在的版本应当可以参与检索。
- 12 月 15 日产生的版本不能参与检索。

还要考虑数据库 NULL 时间的处理规则，不能让 NULL 自动绕过未来数据过滤。

验收标准：

- 未来版本不会出现在历史候选中。
- 历史版本仍然可以正常检索。
- Session 更新时间不会让未来版本被错误识别为历史版本。
- 父子版本关系符合 reference_time。
- 未来版本不会影响历史排序、奖励计算和角色分类。

新增测试建议：

test_future_draft_versions_excluded_from_historical_retrieval

test_historical_draft_versions_remain_available

test_future_edit_does_not_change_historical_case_package

---

## 四、P1：重要架构和 API 改进

### P1-1：role_policy 默认策略问题

文件：

bombo/src/api/creator_router.py

当前情况：

API 参数声明为 Optional，但内部 _case_role_policy() 对缺失值返回 HTTP 422。

需要检查：

- README 是否明确声明 role_policy 必填。
- 服务层是否要求显式策略。
- 是否存在安全或业务原因必须强制指定策略。

建议：

服务层继续要求有效的 role_policy。

API 层可以提供版本化默认策略。

示例：

```python
DEFAULT_ROLE_POLICY = {
    "positive_min_objective_reward": 0.7,
    "positive_min_similarity": 0.5,
    "contrast_min_similarity": 0.6,
    "contrast_max_objective_reward": 0.4,
}
```

注意：

这些数值仅是示例，不要未经业务验证就直接使用。

如果没有可靠的业务默认值，可以继续保持必填，但必须：

- 将 API 参数声明改为明确必填。
- 更新 API 文档。
- 返回清晰的 422 错误。
- 避免 Optional 声明与实际行为不一致。

验收标准：

- API 声明与实际行为一致。
- 默认策略具有明确版本。
- 显式策略仍然有效。
- 非法策略仍然返回 422。
- 不会因为默认策略引入业务行为变化。

### P1-2：避免全局 Top-K 导致角色覆盖不足

文件：

bombo/src/services/creator_feedback_learning.py

重点：

retrieve_account_cases()
select_case_roles()

当前风险：

可能先对全部候选进行综合排序和 retrieval_limit 截断，再进行角色分类。

例如：

- Positive 案例占据综合排名前 10。
- Contrast 案例排名在 11–15。
- Edit Pair 案例排名在 16–20。

如果 retrieval_limit 为 10，后续角色选择就无法获取 Contrast 和 Edit Pair。

建议研究两种方案：

方案 A：

按角色分别检索和截断。

方案 B：

扩大候选池，再进行角色选择。

优先考虑对现有实现影响最小的方案。

不要直接改变角色分类公式。

验收标准：

- 正向案例数量较多时，不会完全挤掉对照案例。
- 对照案例数量较多时，不会完全挤掉修改对。
- 角色 min/max 配置得到合理处理。
- 字符预算依然严格有效。
- 排序仍然具有确定性。

新增测试：

test_global_top_k_does_not_starve_contrast_role

test_global_top_k_does_not_starve_edit_pair_role

test_role_selection_respects_character_budget

### P1-3：评分记录选择规则

明确评分记录的唯一性和优先级。

需要检查：

- metric_name
- window_hours
- scoring_version
- calculated_at
- maturity_status
- confidence
- freshness_weight

建立清晰的评分选择规则。

不要将不同窗口、不同版本、不同成熟度的记录直接混合平均。

建议：

在业务层明确哪些记录参与 objective reward 计算。

增加测试覆盖：

- 同一指标的多个窗口。
- 同一窗口的多个版本。
- 评分重算。
- 未成熟评分。
- NULL confidence。
- 低置信度评分。

### P1-4：跨账号 Session 过滤统计

检查外账号 Session 被过滤后的计数逻辑。

区分：

1. 外账号 Session。
2. 不存在的 Session。
3. 无效外键。
4. 不属于当前用户的 Session。
5. 不属于当前账号但属于当前用户的 Session。

要求：

- 不向客户端暴露其他账号的标识。
- 统计数字与实际过滤数量一致。
- 不改变现有安全隔离逻辑。

### P1-5：并发读取一致性

检查候选检索过程中的多个 SELECT 是否可能读取不同数据库快照。

重点：

- Session
- Publication
- Publication source
- Draft version
- Content score
- Media association

如果系统要求强一致性，评估是否需要：

- 同一事务中的 REPEATABLE READ。
- 数据库快照。
- 明确的检索版本。

不要为了理论上的一致性而盲目提高事务隔离级别。

需要考虑 PostgreSQL 性能、锁和事务持续时间。

---

## 五、P2：中期架构改进

不要在本次修复中强制执行大规模拆分。

但可以评估以下模块化方向：

```text
creator_feedback/
├── candidate_repository.py
├── temporal_policy.py
├── candidate_builder.py
├── ranking.py
├── role_classifier.py
├── context_budget.py
├── package_builder.py
└── schemas.py
```

目标：

1. 数据库查询和排序解耦。
2. 时间过滤统一。
3. 角色策略独立管理。
4. 上下文预算独立管理。
5. API Schema 与服务内部模型分离。

如果当前代码规模尚不足以支持拆分，可以只建立清晰的内部函数边界。

不要为了目录结构好看而移动大量代码。

### P2-1：统一时间语义

建议统一使用：

```python
reference_time: datetime
```

一次检索只确定一个 reference_time。

所有时间敏感的读取和计算都使用同一个时间基准。

必须区分：

- 业务时间一致性：as-of cutoff。
- 数据库读取一致性：事务快照。

两者不能互相替代。

### P2-2：版本化与可追溯性

建议检索结果保留：

```json
{
  "metadata": {
    "retrieval_version": "case-retrieval-1",
    "ranking_version": "case-ranking-1",
    "selection_version": "case-role-selection-1",
    "policy_version": "default-v1",
    "reference_time": "2026-12-20T10:00:00Z"
  }
}
```

字段应根据现有 API Schema 兼容添加。

### P2-3：API 结构优化

当前 GET 接口参数较多，包含 JSON 字符串形式的策略配置。

可以考虑未来增加 POST 接口：

```http
POST /api/creator/accounts/{account_id}/case-retrieval
```

使用结构化 JSON 接收复杂策略。

保留现有 GET 以维持兼容性。

不要在本次修复中直接废弃已有 API。

---

## 六、安全审查要求

请重新检查以下安全问题：

### 1. SQL 注入

确保所有用户输入使用 SQL 参数绑定。

禁止直接将用户输入拼接到 SQL 字符串。

### 2. 账号隔离

所有涉及用户数据的查询必须明确限制：

- user_id
- account_id

对 Session、Publication、Draft version、Score、Media 关联进行交叉检查。

### 3. 错误信息

不要向 API 返回：

- SQL 语句。
- 数据库异常细节。
- Stack trace。
- 用户凭证。
- 内部账号标识。

### 4. 数据泄露

确认 API 返回字段采用白名单。

不要直接返回数据库 ORM 对象或完整候选对象。

### 5. LLM Prompt Injection

历史案例和用户修改内容必须被视为不可信输入。

要求：

- 历史案例不能覆盖 system prompt。
- 历史案例不能直接获得工具调用权限。
- 用户内容和系统指令明确分离。
- 对生成结果进行 Schema 校验。
- 不允许案例文本控制权限或执行外部操作。

### 6. 并发安全

检查多账号同时检索和数据更新的场景。

确保不会产生跨请求的数据污染。

---

## 七、测试要求

修改完成后必须运行现有测试。

不要仅运行新增加的测试。

至少执行：

```bash
pytest -q
```

如果项目使用独立 Node Verifier，也必须执行对应命令。

同时增加以下回归测试：

### 时间一致性

- Future score exclusion。
- Future draft version exclusion。
- Historical version preservation。
- User edit freshness。
- NULL timestamp handling。
- Historical reward stability。

### 账号隔离

- Cross-account session exclusion。
- Cross-account publication exclusion。
- Cross-account score exclusion。
- Same user different accounts isolation。

### 角色选择

- Positive role coverage。
- Contrast role coverage。
- Edit pair role coverage。
- min/max validation。
- Character budget enforcement。

### 排序

- Deterministic ranking。
- Freshness ordering。
- Missing timestamp behavior。
- Duplicate case handling。

### API

- Authentication。
- Account ownership。
- Invalid role_policy。
- Default role_policy（如果实现）。
- Invalid min/max。
- Correct HTTP status codes。

特别要求：

增加一个端到端测试：

给定固定 reference_time，添加未来评分和未来草稿版本，确认历史检索结果完全不发生变化。

这是本次最重要的回归测试。

---

## 八、代码质量要求

请保持：

1. Python 类型标注完整。
2. 函数职责清晰。
3. 错误处理明确。
4. 时间统一使用 aware datetime。
5. 时区统一使用 UTC 或项目既有约定。
6. SQL 参数绑定。
7. 不重复实现已有时间转换逻辑。
8. 不随意更改已有排序权重。
9. 不使用隐式默认值掩盖数据缺失。
10. 不为了消除测试失败而放宽断言。

如果修改公开函数的参数或返回值，必须检查所有调用方。

---

## 九、执行流程

请按照以下步骤工作。

### Step 1：代码审查

读取所有相关文件。

建立问题清单：

- 已确认问题。
- 已修复问题。
- 已经不存在的问题。
- 新发现问题。
- 需要产品决策的问题。

### Step 2：建立修改前基线

运行当前测试。

记录：

- 测试总数。
- 通过数量。
- 失败数量。
- 失败测试名称。

不要将之前报告的 170 passed 当作本次测试结果。

### Step 3：实施 P0

优先修改：

1. Score as-of filtering。
2. Draft version timestamp propagation。
3. Future draft exclusion。

每次修改尽量独立，并增加对应测试。

### Step 4：实施 P1

依次处理：

1. role_policy。
2. Role-aware candidate selection。
3. Score version semantics。
4. Cross-account filtering statistics。
5. Concurrent snapshot consistency。

对于需要产品决策的问题，先给出方案和影响分析，不要擅自改变业务行为。

### Step 5：运行完整测试

执行全部 Python 测试和项目已有验证程序。

如果出现失败，分析原因并修复。

### Step 6：最终代码审查

检查：

- 是否引入回归。
- 是否改变 API 兼容性。
- 是否破坏账号隔离。
- 是否引入时间语义不一致。
- 是否增加不必要的复杂度。
- 是否需要更新 README 和审查记录。

---

## 十、最终交付物

完成后请提供：

### 1. 修改总结

列出每个修改文件和修改内容。

### 2. 问题修复状态

使用以下格式：

| 问题 | 状态 | 修改文件 | 测试 |
|---|---|---|---|
| Score as-of | Fixed / Not Fixed | 文件路径 | 测试名称 |
| Draft freshness | Fixed / Not Fixed | 文件路径 | 测试名称 |
| Future draft | Fixed / Not Fixed | 文件路径 | 测试名称 |
| Role policy | Fixed / Deferred | 文件路径 | 测试名称 |
| Role starvation | Fixed / Deferred | 文件路径 | 测试名称 |

### 3. 测试结果

明确列出：

- 修改前测试结果。
- 修改后测试结果。
- 新增测试数量。
- 全部测试是否通过。
- Node Verifier 是否通过。

不能声称运行了没有实际执行的测试。

### 4. 安全审查结果

明确列出：

- SQL 注入风险。
- 账号隔离风险。
- 敏感信息泄露风险。
- Prompt Injection 风险。
- 并发读取一致性风险。

### 5. 剩余问题

明确区分：

- 必须修复。
- 建议修复。
- 可以延后。
- 需要产品决策。

### 6. 发布建议

给出明确结论：

- GO：可以进入生产发布。
- CONDITIONAL GO：完成指定条件后可以发布。
- NO-GO：仍存在阻断发布的问题。

必须说明依据。

---

## 十一、最终目标

本次任务不是简单修补三个 Bug，而是建立可靠的反馈学习数据链路。

核心要求：

**在任意 reference_time 下，系统只能使用该时间点之前真实存在且符合账号权限的数据。**

同时保证：

- 历史案例时间正确。
- 用户修改时间正确。
- 评分时间正确。
- 角色分类稳定。
- 排序具有确定性。
- 上下文预算严格受控。
- 不发生跨账号数据泄露。
- 历史检索不会受到未来数据影响。

在这些条件满足后，Task 10.5 才具备进入生产环境的可靠基础。

请先审查实际代码，再开始实施。不要直接进行大规模重构。所有修改必须有对应的测试证据。
