# GPT-6 Code Review Checklist

> 请 GPT-6 对 BOMBO Creator Platform 进行全面代码审查

## 项目背景

BOMBO 是一个 AI 驱动的社媒内容创作平台，核心功能是**反馈驱动的二次生成**（Task 10）：
- 从用户历史中检索相关案例（发布内容、用户修改）
- 按相似度、目标奖励、新鲜度、可信度、多样性排序
- 分类为正向案例、对照案例、用户修改对
- 送入 LLM 上下文指导二次生成

**当前状态**: Task 10.5 已完成（170 个测试通过），但审查发现 3 个 Important 问题。

---

## 🔍 请审查以下方面

### 1. 架构与设计

**关键文件**:
- `bombo/src/services/creator_feedback_learning.py` (735-2230 行为 Task 10.5 实现)
- `bombo/src/api/creator_router.py` (774-893 行为 API 层)
- `docs/superpowers/specs/2026-12-18-task10-feedback-design.md`

**审查点**:
- [ ] 分层是否清晰（服务层、API 层、数据层）？
- [ ] 纯函数与有状态函数是否明确分离？
- [ ] 是否有过度耦合或职责不清？
- [ ] 时间语义处理（reference_time）是否一致？

---

### 2. 已知问题验证

**审查报告**: `T10.5-REVIEW-FINDINGS.md`

#### Important #1: 对照角色不可达
```python
# 位置: bombo/src/api/creator_router.py:793
# 问题: role_policy 参数必填但无默认值
```

**问题**:
- API 要求调用方提供 `role_policy` JSON
- 未提供默认值或清晰文档
- 用户无法获得对照案例（相似但得分较低的案例）

**请评估**:
- [ ] 这是否是合理的设计（强制显式配置）？
- [ ] 还是应该提供默认 role_policy？
- [ ] 有更好的解决方案吗？

#### Important #2: 用户修改案例新鲜度缺失
```python
# 位置: bombo/src/services/creator_feedback_learning.py:1176-1181
# 问题: user_edit 案例没有 published_at，freshness 总是 None
```

**问题**:
- 用户修改对（edit_pair）的 freshness 分量恒为 None
- 导致排序权重降低（缺失 0.15 权重）
- 新修改可能排在旧修改之后

**请评估**:
- [ ] 修改对应该用什么时间戳计算新鲜度？
- [ ] `draft_version_created_at` vs `edited_at`？
- [ ] 是否需要在数据库层补充字段？

#### Important #3: 评分行未按 as-of 过滤
```python
# 位置: bombo/src/services/creator_feedback_learning.py:862-868
# 问题: creator_content_scores 读取未用 reference_time 过滤
```

**问题**:
- 读取评分时未过滤 `calculated_at <= reference_time`
- 未来计算的评分可能泄露到历史检索结果
- 违反时间旅行防护原则

**请评估**:
- [ ] 这是否是安全/正确性风险？
- [ ] 修复建议（SQL WHERE 增加 calculated_at 过滤）是否正确？
- [ ] 是否有其他时间语义不一致的地方？

---

### 3. 代码质量

**核心实现**: `bombo/src/services/creator_feedback_learning.py`

**请检查**:
- [ ] **可读性**: 函数命名、注释、文档字符串
- [ ] **可维护性**: 代码复杂度、重复逻辑
- [ ] **错误处理**: 异常处理是否完善？
- [ ] **边界条件**: NULL 处理、空列表、零值
- [ ] **性能**: 有明显的 N+1 查询或效率问题吗？

**关键函数**:
```python
def list_account_case_candidates(db, *, user_id, account_id, ...)
def rank_candidate_cases(candidates, *, objective_mapping, ...)
def select_case_roles(ranked_cases, *, role_policy, max_chars, ...)
def retrieve_account_case_package(db, *, user_id, account_id, ...)
```

---

### 4. 测试覆盖

**测试文件**: `bombo/scripts/test_creator_feedback_learning.py`

**当前状态**: 170 passed, 2 warnings

**请评估**:
- [ ] 测试覆盖率是否充分？
- [ ] 是否有关键路径未测试？
- [ ] 边界条件测试是否完善？
- [ ] 测试是否过于依赖实现细节？

**关键测试场景**:
- 账号隔离（跨账号不泄露）
- 角色分类（正向/对照/修改对）
- 字符预算控制
- 去重（source ID + 文本指纹）
- 未来数据过滤

---

### 5. 安全性

**已通过审查的安全点**（无需重审）:
- ✅ 账号隔离
- ✅ 敏感字段不泄露
- ✅ 字符预算不超标
- ✅ NULL 语义不伪造

**请额外检查**:
- [ ] SQL 注入风险（使用参数化查询吗？）
- [ ] 权限绕过（API 层鉴权是否充分？）
- [ ] 数据泄漏（日志、错误消息是否暴露敏感信息？）
- [ ] 竞态条件（并发访问是否安全？）

---

### 6. API 设计

**端点**: `GET /api/creator/accounts/{account_id}/case-retrieval`

**请评估**:
- [ ] RESTful 设计是否合理？
- [ ] 参数命名是否清晰？
- [ ] 错误响应是否友好？
- [ ] 是否需要分页（当前无分页）？
- [ ] 响应结构是否过于复杂？

**当前响应结构**:
```json
{
  "positive_cases": [...],
  "contrast_cases": [...],
  "edit_pairs": [...],
  "evidence": {...},
  "limitations": [...]
}
```

---

### 7. 数据库设计

**相关表**:
- `creator_content_scores`: 内容评分
- `creator_policy_snapshots`: 策略快照
- `creator_account_sessions`: 账号会话
- `creator_draft_versions`: 草稿版本

**请检查**:
- [ ] 索引是否合理？
- [ ] 外键约束是否完整？
- [ ] 是否有潜在的性能瓶颈？
- [ ] 时间字段类型是否一致（timezone-aware）？

---

### 8. 前端集成

**相关文件**:
- `frontend/src/app/m/feedback/page.tsx`: 反馈页面
- `frontend/src/components/MobileTabBar.tsx`: 导航

**请检查**:
- [ ] 前后端 API 对接是否正确？
- [ ] 错误处理是否友好？
- [ ] TypeScript 类型定义是否完整？
- [ ] 是否有未处理的边界情况？

---

### 9. 文档质量

**核心文档**:
- `README.md`: 项目概述
- `T10.5-REVIEW-FINDINGS.md`: 审查发现
- `docs/superpowers/specs/2026-12-18-task10-feedback-design.md`: 设计文档

**请评估**:
- [ ] 文档是否与代码一致？
- [ ] 新人能否快速上手？
- [ ] 是否有过时或错误的信息？

---

### 10. 额外建议

**开放性问题**:
- [ ] 是否有更好的架构方案？
- [ ] 是否有潜在的可扩展性问题？
- [ ] 是否有技术债需要记录？
- [ ] 是否有性能优化机会？

---

## 🎯 审查优先级

### P0（必须评估）
1. ✅ Important #1: 对照角色不可达
2. ✅ Important #2: 用户修改案例新鲜度缺失
3. ✅ Important #3: 评分行时间过滤

### P1（强烈建议）
4. 代码质量（可读性、可维护性）
5. 测试覆盖（关键路径是否充分）
6. 安全性（SQL 注入、权限绕过）

### P2（如果有时间）
7. API 设计优化
8. 数据库性能
9. 文档完整性

---

## 📝 请提供的反馈格式

```markdown
## 总体评价
- 整体代码质量: ⭐⭐⭐⭐☆ (1-5 星)
- 是否建议重构: 是/否
- 主要优点: ...
- 主要问题: ...

## 已知问题评估
### Important #1: 对照角色不可达
- 严重程度: Critical / Important / Minor
- 是否需要修复: 是/否
- 修复建议: ...

### Important #2: 用户修改案例新鲜度缺失
- 严重程度: Critical / Important / Minor
- 是否需要修复: 是/否
- 修复建议: ...

### Important #3: 评分行时间过滤
- 严重程度: Critical / Important / Minor
- 是否需要修复: 是/否
- 修复建议: ...

## 新发现的问题
1. [问题描述]
   - 位置: [文件:行号]
   - 严重程度: Critical / Important / Minor
   - 建议: ...

## 架构建议
...

## 代码质量建议
...

## 测试建议
...

## 安全建议
...

## 其他建议
...
```

---

## 📚 参考资料

- **仓库**: https://github.com/Awaawat/bombo-creator-platform
- **主要实现**: `bombo/src/services/creator_feedback_learning.py`
- **API 层**: `bombo/src/api/creator_router.py`
- **测试**: `bombo/scripts/test_creator_feedback_learning.py`
- **设计文档**: `docs/superpowers/specs/2026-12-18-task10-feedback-design.md`
- **审查报告**: `T10.5-REVIEW-FINDINGS.md`

---

**感谢你的审查！** 🙏

请尽量详细地指出问题和改进建议，我们会根据你的反馈进行优化。
