# BOMBO Creator Platform

> AI-powered social media content creation platform with feedback-driven learning

## 项目概述

BOMBO 是一个面向创作者的智能内容生成平台，支持：
- 🤖 AI 文案生成（基于用户历史和反馈）
- 📊 内容表现追踪与分析
- 🔄 反馈驱动的二次生成（Task 10）
- 🎯 创作话题管理
- 📱 移动端优先设计

## 技术栈

### 后端（bombo/）
- **语言**: Python 3.11+
- **框架**: FastAPI
- **数据库**: PostgreSQL (PGlite for dev/test)
- **ORM**: SQLAlchemy
- **测试**: pytest (170+ tests)

### 前端（frontend/）
- **框架**: Next.js 14 (App Router)
- **语言**: TypeScript
- **UI**: Tailwind CSS
- **测试**: Jest + React Testing Library

### Agent 服务（agent-service/）
- **运行时**: Node.js + TypeScript
- **功能**: LLM 调用、文案生成、反馈解析

## 项目结构

```
bombo-friend/
├── bombo/                      # Python 后端
│   ├── src/
│   │   ├── api/               # FastAPI 路由
│   │   │   └── creator_router.py  # 创作者 API（含 Task 10.5.4）
│   │   ├── services/          # 业务逻辑
│   │   │   └── creator_feedback_learning.py  # Task 10 核心实现
│   │   └── models/            # 数据模型
│   ├── scripts/
│   │   └── test_creator_feedback_learning.py  # 170+ 测试
│   ├── migrations/            # 数据库迁移
│   └── verify/
│       └── creator.mjs        # Node 集成验证
├── frontend/                   # Next.js 前端
│   └── src/
│       ├── app/
│       │   └── m/feedback/    # 反馈页面（Task 10 前端）
│       └── components/
├── agent-service/             # LLM Agent 服务
│   ├── src/
│   │   └── creator-agent.ts   # 文案生成 Agent
│   └── test/
└── docs/                      # 项目文档
    └── superpowers/
        ├── specs/             # 设计文档
        └── task-packs/        # 任务分解

```

## 核心功能：Task 10 反馈驱动的二次生成

### 功能描述
从用户历史中检索相关案例（发布内容、用户修改），按相似度、目标奖励、新鲜度、可信度、多样性排序，分类为正向案例、对照案例、用户修改对，送入 LLM 上下文指导二次生成。

### 实现模块

#### 后端服务层（`src/services/creator_feedback_learning.py`）

| 函数 | 功能 | 状态 |
|------|------|------|
| `list_account_case_candidates` | 账号内候选查询（发布+修改） | ✅ 99 tests |
| `rank_candidate_cases` | 确定性排序（五分量公式） | ✅ 115 tests |
| `retrieve_account_cases` | 基础检索服务 | ✅ 127 tests |
| `select_case_roles` | 角色分类（正向/对照/修改对） | ✅ 146 tests |
| `retrieve_account_case_package` | 组合入口（查询+排序+分类+预算） | ✅ 146 tests |

#### API 层（`src/api/creator_router.py`）

```
GET /api/creator/accounts/{account_id}/case-retrieval
```

**参数**：
- `objective_mapping`: 目标权重（JSON）
- `role_policy`: 角色阈值（JSON，必填）
- `max_chars`: 字符预算（1-12000）
- `publication_limit`, `edit_pair_limit`, `retrieval_limit`: 数量上限
- `positive_min/max`, `contrast_min/max`, `edit_pair_min/max`: 角色数量配置

**响应**：
```json
{
  "positive_cases": [...],
  "contrast_cases": [...],
  "edit_pairs": [...],
  "evidence": {
    "role_counts": {...},
    "chars_budget": 4000,
    "chars_used": 2978,
    "minimums_met": true
  },
  "limitations": [...]
}
```

#### 测试覆盖
- **Python pytest**: 170 passed, 2 warnings
- **Node Verifier**: T10.5 段落全部通过
- **覆盖率**: 候选查询、排序、角色分类、预算控制、去重、账号隔离、API 认证

### 数据库模型

#### `creator_content_scores`
存储内容表现评分（impressions、followers_gained 等），支持多窗口期、百分位、成熟度标记。

#### `creator_policy_snapshots`
策略快照（目标权重、时间窗口、版本），确保历史可追溯。

#### `creator_account_sessions`, `creator_draft_versions`
关联发布内容、草稿版本、用户修改记录。

## 已知问题与修复建议

**审查日期**: 2026-12-21  
**审查者**: reviewer (medium tier)  
**判定**: NEEDS_FIX

### 🔴 Important（3 个）

1. **对照角色在唯一公开入口不可达**
   - 位置: `src/api/creator_router.py:793`
   - 问题: `role_policy` 参数必填但无默认值或引导
   - 影响: 用户无法获得对照案例

2. **用户修改案例的新鲜度分量恒缺失**
   - 位置: `src/services/creator_feedback_learning.py:1176-1181`
   - 问题: user_edit 案例无 `published_at`，freshness 总是 None
   - 影响: 修改对排序权重降低

3. **评分行未按 as-of 时刻过滤**
   - 位置: `src/services/creator_feedback_learning.py:862-868`
   - 问题: `creator_content_scores` 读取未用 `reference_time` 过滤 `calculated_at`
   - 影响: 未来计算的评分可能泄露

### 🟡 Minor（2 个）

4. **外账号 session 过滤残留计数**
5. **角色数量参数未校验 min ≤ max**

**详细修复建议**: 见 `T10.5-REVIEW-FINDINGS.md`

## 安全性确认

✅ 以下方面已通过审查：
- 账号隔离（无串账号风险）
- 敏感字段（无 user_id/token/API key 泄露）
- 用户偏好混淆（is_user_preference 未被误用）
- 字符预算（严格不超过 max_chars）
- NULL 语义（缺失分量保持 None）

## 快速开始

### 本地开发

```bash
# 1. 安装后端依赖
cd bombo
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 2. 运行测试
cd bombo
../.venv/Scripts/python.exe -m pytest scripts/test_creator_feedback_learning.py -q

# 3. 启动后端
cd bombo
uvicorn src.main:app --reload

# 4. 安装前端依赖
cd frontend
npm install

# 5. 启动前端
npm run dev

# 6. 启动 Agent 服务
cd agent-service
npm install
npm run dev
```

### 验证

```bash
# Node 集成验证
node bombo/verify/creator.mjs
```

## 文档

- **设计文档**: `docs/superpowers/specs/2026-12-18-task10-feedback-design.md`
- **任务分解**: `docs/superpowers/task-packs/2026-12-19-task10-microtasks.md`
- **审查报告**: `.superpowers/sdd/2026-12-18-task10-feedback/task-10.5.R-report.md`
- **修复建议**: `T10.5-REVIEW-FINDINGS.md`
- **架构决策**: `ARCHITECTURE.md`
- **进度跟踪**: `PROGRESS.md`

## 贡献

本项目目前处于开发阶段，欢迎：
- 🐛 Bug 报告
- 💡 功能建议
- 🔍 代码审查
- 📝 文档改进

## License

MIT

---

**状态**: Task 10.5 已完成实现和审查，待修复 3 个 Important 问题后进入 Task 10.6（策略包接入文案生成）。
