# BOMBO 项目状态调查报告（供 GPT-6 建立长期技术上下文）

- **调查日期**：2026-12-21（以工作区文件时间与 Git 提交时间为准）
- **调查范围**：只读调查 + 运行安全本地测试。**未修改任何业务代码**，未连接真实数据库，未调用付费 API，未部署。
- **调查主目录**：`D:\pi二次开发\.worktrees\creator-topics\bombo-friend`
- **报告性质**：代码事实 > 测试结果 > 文档声明 > Agent 推断。凡未经本次实测确认的，均显式标注。

> 阅读约定：本文中
> - **[事实]** = 直接来自代码/文件/Git 的可核对内容，附文件路径与行号。
> - **[实测]** = 本次实际运行测试得到的结果。
> - **[文档]** = 项目文档的声明（可能与代码冲突，冲突处以代码为准）。
> - **[推断]** = 基于事实的判断，非直接观测。
> - 优先级：**P0** 阻断核心能力/存在安全或数据正确性风险；**P1** 严重削弱产品价值或生产可用性；**P2** 质量/可维护性/体验问题；**P3** 改进建议。

---

## 1. 项目概述

### 1.1 BOMBO 是什么

BOMBO 是一个 **AI 驱动的社媒内容创作平台（Creator Platform）**，外加一套继承下来的 **B 站视频热度监控系统**（原站遗留系统）。

两者共存在同一份代码里但技术栈、目录、路由、数据库表几乎不重叠：

| 子系统 | 定位 | 主要目录 | 后端入口 | 前端入口 |
|---|---|---|---|---|
| B 站热度监控（遗留） | 爬取 B 站视频 → 三层热度判定 → 上榜/衰退 → AI 解析 | `bombo/src/crawlers/`、`src/services/hot_judge.py`、`src/tasks/` | `src/api/api_router.py`（63 个路由） | `frontend/src/app/(dashboard)/`、`/m/my-feed`、`/m/analysis`、`/m/search` |
| Creator Platform（新） | 账号策略 → 选题 → 文案/图片创作 → 发布 → 反馈 → **基于历史反馈的二次生成** | `bombo/src/api/creator_router.py`（56 个路由）、`src/services/creator_*.py`、`bombo/agent-service/` | `src/api/creator_router.py` | `frontend/src/app/m/{strategy,topics,copywriting,feedback,references,images,writing-skills}` |

**[推断]** 项目的当前重心已完全转移到 Creator Platform；遗留 B 站监控部分处于"能用但不维护"状态，且其测试正在腐化（见 §11）。

### 1.2 仓库嵌套与"双仓分裂"（重要）

当前工作区存在 **两层 Git 仓库共用同一个物理目录**，这是本次调查发现的最需要优先处理的流程风险：

```
D:\pi二次开发                         ← 外层仓库 A（Pi 工作区）
  ├─ .git  (main @ 566de65)
  ├─ docs/, PROGRESS.md, PLAN.md, ARCHITECTURE.md, DECISIONS.md
  └─ .worktrees/creator-topics/        ← 外层仓库 A 的 worktree
       ├─ .git → 指向 A 的 .git/worktrees/...（branch: feat/creator-topics @ af9554b）
       ├─ docs/superpowers/{specs,plans,task-packs}/     ← Task 10 设计/计划/微任务包在这里
       ├─ T10.5-REVIEW-FINDINGS.md                     ← 审查发现文档在这里
       ├─ .superpowers/CURRENT_TASK.md
       └─ bombo-friend/              ← 物理目录 = 内层仓库 B 的工作区
            └─ .git/  (独立仓库，main @ 77641a3)      ← github.com/Awaawat/bombo-creator-platform
```

**[事实]** 外层 worktree `feat/creator-topics` 的 `git status --short` 有 **82 个已跟踪文件的未提交修改**，其中包含 `bombo-friend/bombo/src/services/creator_feedback_learning.py`（+2050 行）、`src/api/creator_router.py`（+1152 行）、`scripts/test_creator_feedback_learning.py`（+3846 行）——这些正是 **Task 10.5 的全部实现**，而它们**已经被内层仓库 B 提交**（`ca75c1b`、`77641a3`）。

**[事实]** 外层仓库 A 的最后一次涉及该文件的提交是 `af9554b`（Task 10.3.2 评分落库）。

**[推断]** 风险：两个仓库同时跟踪同一批文件。外层仓库的一次 `git checkout`/`reset`/`stash` 就会把内层仓库已提交的 T10.5 实现覆盖掉，且两边的 `git log` 会互相矛盾。**P1（流程风险）**，建议要么把 `bombo-friend/` 在外层仓库中改为 submodule/gitlink，要么确定单一事实来源并删除另一侧跟踪。

### 1.3 一句话现状

**Creator Platform 已经完成到 "Task 10.5 案例检索 API 有测试覆盖" 的程度，但 Task 10 真正的产品闭环——"把检索到的历史案例喂给 AI 做二次生成"——尚未实现（Task 10.6 未开始），并且检索链路在真实运行环境下拿不到任何客观奖励信号。**

---

## 2. 项目目录和技术栈

### 2.1 目录树（已排除 node_modules / .git / 缓存 / .venv）

```
bombo-friend/
├── README.md                       # 项目说明（含已过时的版本与测试数）
├── GPT6-P0-FIXES-UPDATE.md         # 未跟踪文件：T10.5 三个 P0 修复的说明
├── REVIEW-CHECKLIST-FOR-GPT6.md    # 给 GPT-6 的审查清单
├── .venv/                          # Python 虚拟环境（Python 3.12）
├── verify/                         # Node 驱动的集成验收器（PGlite 内存库）
│   ├── creator.mjs                 # 主验收器（517 行）
│   ├── creator-node-e2e-server.mjs
│   ├── process-lifecycle.mjs / .test.mjs
│   ├── tmp-t1031-fix2-onconflict.mjs / tmp-t1031-null-window-check.mjs  ← 临时脚本未清理
│   └── package.json
└── bombo/
    ├── Dockerfile.backend
    ├── docker-compose.yml          # 8 个服务
    ├── nginx.conf                  # 反向代理（80 端口，TLS 段被注释）
    ├── requirements.txt
    ├── package.json                # 仅 husky/lint-staged
    ├── .github/workflows/deploy.yml + deploy.sh
    ├── .husky/
    ├── agent-service/              # Node/TypeScript AI Agent
    │   ├── package.json            # @bombo/creator-agent 0.1.0
    │   ├── src/{creator-agent.ts, image-provider.ts, server.ts}
    │   └── test/{creator-agent.test.mjs, image-provider.test.mjs, server.test.mjs}
    ├── frontend/                   # Next.js App Router
    │   ├── package.json
    │   ├── next.config.mjs
    │   ├── .env.local.example
    │   └── src/
    │       ├── app/                # 30 个 page.tsx
    │       ├── components/         # MobileTabBar / Header / Sidebar / 图表组件
    │       └── lib/{api.ts, creator-api.ts, image-api.ts, store.ts, providers.tsx}
    ├── scripts/
    │   ├── init_db.sql              # 6 张遗留表
    │   ├── migration_*.sql          # 20 个迁移脚本（creator_* 8 个）
    │   ├── test_creator_*.py        # 6 个「非 pytest」集成脚本
    │   ├── test_fastapi_lifecycle*.py
    │   └── local_crawler_runner.py / run_discovery.py / sync_indexes.sql
    ├── src/
    │   ├── main.py                  # FastAPI 应用装配 + 调度器线程
    │   ├── config.py                # pydantic Settings
    │   ├── api/{api_router.py, creator_router.py, routes/}
    │   ├── models/                  # 11 个 SQLAlchemy 模型（全部遗留系统）
    │   ├── services/                # 27 个服务模块
    │   ├── tasks/{scheduler,video_tasks,subscription_tasks,user_feed_tasks}.py
    │   ├── utils/{database.py, logger.py}
    │   ├── crawlers/                # B 站爬虫
    │   └── skills/
    └── tests/                       # 11 个遗留系统 pytest 文件
```

### 2.2 技术栈（以 `package.json` / `requirements.txt` 实测为准）

| 层 | 技术 | 版本（实际声明） | 证据 |
|---|---|---|---|
| 后端 | Python | 3.12（`.venv`）；README 称 "3.11+" | `.venv/Lib/site-packages/...cpython-312` |
| 后端框架 | FastAPI + Pydantic v2 + SQLAlchemy 2.x + uvicorn | 见 `requirements.txt` | `bombo/requirements.txt` |
| 数据库 | PostgreSQL 15（生产/开发）+ **PGlite**（隔离测试，进程内 Postgres） | `postgres:15-alpine` | `docker-compose.yml`、`verify/creator.mjs` |
| 缓存 | Redis 7 | `redis:7-alpine` | `docker-compose.yml` |
| 对象存储 | MinIO（私有，图片资产） | `RELEASE.2024-09-18` | `docker-compose.yml` |
| 前端 | **Next.js `^15.2.0` + React `^19.0.0`** + Tailwind 3 + zustand + react-query + echarts | 见 `frontend/package.json` | **README 说 Next.js 14 → 冲突** |
| 前端测试 | Jest 29 + @testing-library/react 16 | `frontend/package.json` | — |
| Agent | Node ≥ 22.19 + TypeScript 5.7 + `@earendil-works/pi-coding-agent` 1.8.0 + typebox | `agent-service/package.json` | — |
| Agent 测试 | `node --test`（Node 内置测试运行器） | `npm test` = build + `node --test test/*.test.mjs` | — |
| 后端测试 | pytest + FastAPI TestClient | — | `bombo/scripts/test_*.py` |
| 迁移 | **手写 `.sql` 脚本 + `CREATE TABLE IF NOT EXISTS` 幂等模式**；`requirements.txt` 里有 `alembic==1.13.1` 但**仓库内无 `alembic.ini` / `env.py`** | — | 已实测 `find` 无结果 |

### 2.3 启动方式（实测自文档与脚本）

```bash
# 后端
cd bombo && uvicorn src.main:app --port 8000     # 或 python -m src.main

# 前端
cd bombo/frontend && npm run dev                  # http://127.0.0.1:3000

# Agent
cd bombo/agent-service && npm run build && npm start   # 默认 127.0.0.1:8765

# 集成验收（本项目的主验收手段）
cd bombo-friend && node verify/creator.mjs                 # 隔离 PGlite
cd bombo-friend && node verify/creator.mjs --node-http-e2e  # 双服务 HTTP E2E
```

---

## 3. 整体架构和模块调用关系

### 3.1 运行时架构（Creator Platform）

```mermaid
graph TB
    subgraph Browser["浏览器"]
        FE["Next.js 15 / React 19<br/>src/app/m/**"]
    end

    subgraph Backend["FastAPI 进程 :8000"]
        CR["creator_router.py<br/>56 路由"]
        AR["api_router.py<br/>63 路由（遗留）"]
        SVC["services/<br/>creator_*.py"]
        SCH["tasks/scheduler.py<br/>后台线程"]
        AUTH["auth_service.py<br/>内存会话表"]
    end

    subgraph Agent["creator-agent (Node/TS) :8765"]
        SRV["server.ts<br/>HMAC 共享密钥 + Bearer 校验"]
        AG["creator-agent.ts<br/>Pi Coding Agent SDK"]
        IP["image-provider.ts"]
    end

    subgraph Data["数据层"]
        PG[("PostgreSQL 15")]
        RD[("Redis 7")]
        MN[("MinIO<br/>私有图片")]
    end

    FE -- "Bearer Token<br/>HTTP/JSON" --> CR
    FE -- "旧 /api/videos 等" --> AR
    CR --> SVC
    AR --> SVC
    SVC --> PG
    SVC --> RD
    CR -- "x-bombo-service-key<br/>CREATOR_SERVICE_SECRET" --> SRV
    SRV --> AG
    SRV --> IP
    AG -- "只读 3 个工具<br/>strategy / baseline / references" --> CR
    IP --> MN
    SCH --> PG
    AUTH --> PG
```

### 3.2 Creator Platform 的实际调用链（代码事实）

| 环节 | 代码位置 | 说明 |
|---|---|---|
| 登录 | `POST /api/auth/login` → `auth_service.authenticate()` | token 存内存 dict |
| 账号管理 | `creator_router.py:683 create_account` / `:675 list_accounts` | `creator_accounts` 表 |
| 账号策略 | `:696 get_strategy` / `:706 save_strategy` | `account_strategies` + `account_strategy_versions` |
| 选题 | `POST /api/creator/accounts/{id}/topics`（`creator_router.py:252`） | 转发到 Node Agent `/internal/topics` |
| 文案 | `POST /api/creator/writing-sessions`（`:480`）、`POST .../turns`（`:530`） | 转发 Node Agent `/internal/copywriting` |
| 图片 | `POST /api/creator/image-sessions/{id}/generate`（`:1488`） | 转发 Node Agent `/internal/generate-images` |
| 发布记录 | `POST /api/creator/publications`（`:893`） | `content_publications` |
| 表现数据 | `POST /api/creator/metrics`（`:1208`）、`POST /api/creator/business-events`（`:1243`） | `metric_snapshots` / `business_events` |
| 反馈观察 | `POST /api/creator/publications/{id}/feedback-observations`（`:1090`） | `creator_feedback_observations`，双时态 |
| **案例检索** | `GET /api/creator/accounts/{id}/case-retrieval`（`:834`） | `creator_feedback_learning.retrieve_account_case_package` |
| **二次生成** | **不存在** | **Task 10.6 未实现，见 §6.5 / §9.4** |

### 3.3 关键耦合与复杂度观察

**[事实]** `bombo/src/services/creator_feedback_learning.py` 共 **2237 行**，承担了 6 类完全不同的职责：

1. 纯函数评分原语（`:32–115`：`freshness_weight`、`percentile_score`、`shrunk_rate`、`confidence_from_sample`、`aggregate_publication_windows`、`score_observation`、`observation_window`）
2. 反馈观察写入（`:115 append_metric_observation`）
3. 多目标奖励与策略评估（`:164–414`：`default_objective_weights`、`validate_objective_weights`、`multi_objective_reward`、`evaluate_policy`、`update_weights_from_sample`）
4. 策略快照 CRUD（`:415–596`：`create_policy_snapshot`、`get_active_policy_snapshot`、`rollback_policy_snapshot`）
5. 评分落库（`:597 calculate_publication_scores`）
6. **案例检索全套**（`:667–2237`：候选查询 → 排序 → 角色分类 → 预算 → 组包）

**[推断]** 这个文件是明显的"上帝模块"，Task 10.6 接入生成链路后还会继续膨胀。建议在 T10.6 之前或之中拆分为 `feedback_scoring.py` / `policy_snapshot.py` / `case_retrieval.py` 三块。**P2**

**[事实]** `bombo/src/api/creator_router.py` 共 **1857 行 / 56 个路由**，所有 creator 路由共用同一个 `current_user` 依赖与 `account_owned()` 归属校验。

**[事实]** 重复实现：`creator_review.py` 提供 `account_baseline()`、`rate()`，而 `creator_feedback_learning.multi_objective_reward()` / `evaluate_policy()` 又是另一套目标权重逻辑，两者命名与语义相近但未打通。**P2**

---

## 4. 产品功能完成情况

状态口径：**已实现且有测试验证** / **已实现但未充分验证** / **部分实现** / **仅有设计或接口** / **未实现** / **待确认**。

| 功能 | 实现状态 | 相关代码位置 | 测试情况 | 当前问题 |
|---|---|---|---|---|
| 用户注册 | 已实现，未充分验证 | `src/api/api_router.py` → `auth_service.register_user()` | `tests/test_auth.py` **失败**（`TypeError: UserSession...`） | 见 §11 遗留测试腐化 |
| 用户登录 | 已实现，未充分验证 | `auth_service.authenticate()` + `generate_token()` | `tests/test_auth.py::test_authenticate_success` **失败** | token 无随机 nonce、依赖默认 SECRET_KEY（P1） |
| 会话/令牌 | 已实现但设计薄弱 | `auth_service._sessions`（内存 dict） | 无独立测试 | 重启即失效、不可多副本、不可持久吊销（P1） |
| 社媒账号管理 | 已实现且有测试验证 | `creator_router.py:675/683` | `verify/creator.mjs` 覆盖 | 无 |
| 创作目标/内容方向（账号策略） | 已实现且有测试验证 | `creator_router.py:696/706/727` | verifier 覆盖；前端 `src/app/m/strategy/page.tsx` 有 Jest | 前端策略页未纳入 Jest 覆盖 |
| AI 选题生成 | 已实现且有测试验证（假模型 E2E） | `creator_router.py:252` → Node `/internal/topics` → `creator-agent.ts` | `verify/creator.mjs --node-http-e2e`；前端 `m/topics/page.http.test.tsx` | **真实模型调用从未验收**（无 API Key 环境） |
| 文案创作（多轮对话 + 版本工作区） | 已实现且有测试验证 | `creator_router.py:480/530/580/626` → Node `/internal/copywriting` | verifier + `m/copywriting/*.test.tsx` | 同上 |
| 图片生成 | 已实现但未充分验证 | `creator_router.py:1439–1834`；`agent-service/src/image-provider.ts` | verifier + `m/images/*.test.tsx`；**未启动真实 MinIO / 真实图像供应商** | 生产凭据与真实供应商未验收 |
| 内容发布记录 | 已实现且有测试验证 | `creator_router.py:893` `create_publication` | verifier | 无 |
| 发布↔草稿版本来源关联 | 已实现且有测试验证 | `creator_router.py:1130 link_publication_images`、`creator_publication_sources` | `scripts/test_creator_feedback_learning.py`（T10.1） | 无 |
| 内容表现数据收集 | 已实现且有测试验证 | `creator_router.py:1208 save_metrics`、`1243 save_business_events` | verifier；前端 `m/feedback/page.tsx` | 无 |
| 内容表现分析（基线/中位数） | 已实现且有测试验证 | `services/creator_review.py:account_baseline()` | verifier（基线窗口、缺失值、零播放） | 无 |
| 用户反馈收集 | 已实现且有测试验证 | `creator_router.py:1090 create_feedback_observation`（双时态） | T10.2 隔离回归 | 无 |
| 用户修改记录 | 已实现且有测试验证 | `creator_draft_versions`（`migration_creator_copywriting.sql:82`） | `m/copywriting/[sessionId]/workbench/page.test.tsx` | 无 |
| **历史内容检索（案例检索）** | **已实现且有单测，但公开 API 路径上功能残缺** | `creator_feedback_learning.retrieve_account_case_package`（`:2180`）→ `creator_router.py:834` | `scripts/test_creator_feedback_learning.py` **180 passed** | **对照案例结构性不可达（P0）、正向案例在真实库中恒为空（P0）**，详见 §7 |
| **基于历史反馈的二次生成** | **未实现** | 无。`strategy_package` / `generation_context` 全仓库零命中 | 无 | **Task 10.6 尚未开始（见 §14 任务包）** |
| 创作策略学习（策略快照） | 已实现且有测试验证 | `creator_feedback_learning.create_policy_snapshot`（`:500`）、`rollback_policy_snapshot`（`:566`）、`creator_router.py:737/749/759` | T10.4.x 隔离回归，verifier 通过 | 同样**无生产写入入口**（见 §7.6） |
| Agent 与 LLM 交互 | 已实现且有测试验证 | `agent-service/src/creator-agent.ts`（Pi Coding Agent SDK） | `npm test` **35 passed** | 无 |
| 前端展示与用户操作流程 | 已实现且有测试验证（部分） | `frontend/src/app/m/**` | Jest **13 suites / 60 tests passed** | `/m/topics/demo` 是**纯虚构数据演示页**；`/m/analysis`、`/m/search`、`/m/my-feed` 仍接遗留 `/api/videos` |

### 4.1 用户可走通的完整创作流程（代码层面）

```
注册/登录 → 创建社媒账号 → 设定策略(核心价值/受众/目标/语气)
   → 选题（想法 → 冲突评估 → 确认 → 出题）
   → 导入题卡 → 文案多轮对话 → 接受/编辑为用户版本
   → 可选：生图（参考图 → 异步任务 → 成品图）
   → 登记发布记录(可关联草稿版本/图片)
   → 回填表现数据(metric_snapshots / business_events)
   → 反馈页查看基线与指标趋势
   ✖ 到此为止：没有"用我的历史案例再生成一版"的入口
```

**[推断]** 上表最后一步是 BOMBO 全部产品价值的核心（"反馈驱动的二次生成"），目前 **断在链路上**，是 MVP 的关键缺口。

---

## 5. 后端实现情况

### 5.1 路由结构

- `src/main.py` 装配 12 个 legacy router（`api_router.py` 内含 63 个路由）+ `creator_router`（56 个路由）。
- Creator Platform 全部路由前缀 `/api/creator`，**全部**通过 `Depends(current_user)` 认证（`creator_router.py:172`）。
- **[事实]** `current_user` 要求 `Authorization: Bearer <token>`，token 由 `auth_service.verify_token()` 校验，查不到或过期返回 401。

### 5.2 Service 层

`src/services/` 共 27 个模块，其中 Creator 相关 8 个：

| 模块 | 职责 | 行数量级 |
|---|---|---|
| `creator_feedback_learning.py` | 评分、策略快照、案例检索（**上帝模块**） | 2237 |
| `creator_copywriting.py` | 文案会话、消息、版本 | 中 |
| `creator_images.py` | 图片会话/任务/资产 | 中 |
| `creator_experiments.py` | 定位实验、确认令牌（HMAC） | 中 |
| `creator_references.py` | 参考库收藏与检索 | 小 |
| `creator_review.py` | 基线统计与 `rate()` | 小 |
| `image_credentials.py` | 用户自带图像供应商凭据（Fernet 加密） | 小 |
| `image_storage.py` | MinIO 私有存储 | 小 |

### 5.3 数据模型与 ORM 的错配

**[事实]** `src/models/__init__.py` 只导出 11 个 **遗留系统** 的 SQLAlchemy 模型（`Video`、`ChannelConfig`、`User`、`UserSession`、`AIAnalysisResult` …），**Creator Platform 的 20+ 张表一张 ORM 模型都没有**。

**[事实]** Creator Platform 全部通过 `db.execute(text("..."))` 裸 SQL 访问（`creator_router.py` 与 `creator_feedback_learning.py` 中几十处）。

**[推断]** 后果：
- 没有 ORM 层的类型/约束保护，列名错误只会在运行期暴露；
- 迁移脚本（`migration_creator_*.sql`）成为唯一的 schema 事实来源，与代码里硬编码的列名存在漂移风险；
- 无法做 ORM 级的关系导航，N+1 风险需要人工避免（当前靠 `= ANY(:pids)` 批量取，已做对）。

**P2**。

### 5.4 数据库连接与事务

- `src/utils/database.py`：`Database.get_engine()` 用 `pool_size` / `max_overflow=20` / `pool_pre_ping=True`；`get_db_session()` 上下文管理器 **成功时 commit、异常时 rollback**。
- **[事实]** 所有读取型 API 也走 `get_db_session()`，即读操作结束后会执行一次 `commit()`（无害但多余）。
- **[事实]** `list_account_case_candidates()` 内部执行 **多条独立 SELECT**（publications → sources → sessions → versions → scores → observations），未使用 `REPEATABLE READ`，在默认 READ COMMITTED 下**各语句可能看到不同快照** → 案例包内可能出现跨时刻的不一致（例如 publication 已删除但 score 仍在）。**P2**。

### 5.5 认证、权限与账号隔离

**[事实]**
- `current_user()`（`creator_router.py:172`）是唯一的认证入口。
- `account_owned()`（`:183`）以 `WHERE id=:id AND user_id=:uid` 查询，**不存在则 404**（不区分"不存在"和"无权限"，避免账号枚举）。
- `publication_owned()`（`:235`）同模式。
- `creator_feedback_learning` 内所有 SQL 均同时绑定 `user_id` 与 `account_id`，并在 `retrieve_account_cases`（`:1620`）再次做归属校验（`foreign_count`）。
- `creator_router.py` 的图片资产端点 `:1710 get_image_asset_content` 也做了归属校验。

**[推断]** 账号隔离是本项目做得最扎实的部分之一，与既有审查结论一致（`T10.5-REVIEW-FINDINGS.md` 第 1 项 ✅）。

### 5.6 输入验证

**[事实]** 所有请求体继承 `class Input(BaseModel): model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)`，并普遍使用 `Field(min_length=..., max_length=...)`；`Input` 之外还有 `Literal` 白名单（如 `objective: Literal["reach","followers","leads","revenue"]`）。
**[事实]** `utc_time()`（`:242`）强制时间戳带时区、且不可为未来时间。
**[事实]** `creator_router.py:834` 的 case-retrieval 路由用 `Query(ge=..., le=...)` 限制所有数值参数上限。
**[事实]** `_case_objective_mapping()` / `_case_role_policy()` 对 JSON 参数做类型与有限性校验。

### 5.7 异常处理

- **[事实]** case-retrieval 路由的异常映射是全项目最规范的一处：`_case_retrieval_error_detail()`（`:816`）把内部 `ValueError` 映射成受控中文提示；`except Exception` 分支统一返回 `"案例检索失败，请稍后重试"`，**不外泄 SQL/堆栈/凭据**。
- **[事实] 反例** `src/main.py` 末尾的全局异常处理器 `global_exception_handler` 直接返回 `{"detail": str(exc)}` —— **内部异常文本会原样返回给客户端**（含数据库错误、SQL 片段、路径）。**P1 安全问题**，见 §12。
- **[事实]** SQLAlchemy 异常在多处被翻译成 503（`creator_router.py:_persist_positioning_result`），这一部分处理良好。

### 5.8 日志与并发

- **[事实]** `src/utils/logger.py` 存在，但 Creator Platform 的 Service 层**几乎不写日志**，全部靠 `print` 或无输出。**[推断]** 线上排障能力弱。**P2**
- **[事实]** 并发控制做得不错：`account_owned(db, ..., lock=True)` 使用 `SELECT ... FOR UPDATE`；`creator_experiment_confirmations` 有唯一约束；verifier 有 "PGlite concurrent confirmation claim: simultaneous dispatch, one winner and one final row OK" 的并发用例。

---

## 6. Task 10 反馈学习系统分析

### 6.1 Task 10 的设计意图（文档）

**[文档]** Task 10 = "反馈驱动的二次生成"：从用户历史中检索相关案例 → 按相似度/目标奖励/新鲜度/可信度/多样性排序 → 分为正向案例、对照案例、用户修改对 → 送入 LLM 上下文指导二次生成。

设计文档 `docs/superpowers/specs/2026-12-18-task10-feedback-design.md` 与微任务包 `docs/superpowers/task-packs/2026-12-19-task10-microtasks.md` 位于 **外层 worktree**（`D:\pi二次开发\.worktrees\creator-topics\docs\...`），**不在内层仓库内**。

微任务包把 Task 10 拆为 26 个可派工任务：

| 阶段 | 任务 | 状态（代码事实） |
|---|---|---|
| T10.1 | 发布来源关联 | ✅ 已实现（`creator_publication_sources`） |
| T10.2 | 双时态反馈观察 | ✅ 已实现（`creator_feedback_observations`） |
| T10.3 | 确定性评分落库/API | ⚠️ 落库服务已实现但**无生产调用方**；API 只有 GET |
| T10.4 | 多目标策略快照 | ⚠️ CRUD 已实现，但**无生产写入入口** |
| T10.5 | 历史案例检索 | ✅ 已实现（有单测），但**公开 API 路径功能残缺** |
| **T10.6** | **策略包接入文案生成** | ❌ **完全未开始** |
| T10.7–10.9 | 图片反馈 / 模型注册 / 自研评分模型 | ❌ 未开始（计划中后置） |

### 6.2 数据流全景（代码事实 + 缺口标注）

```mermaid
flowchart TD
    A1["content_publications<br/>用户发布记录"] --> C
    A2["creator_publication_sources<br/>发布↔草稿版本/图片关联"] --> C
    A3["creator_draft_sessions<br/>creator_draft_versions<br/>用户改稿记录"] --> C
    A4["creator_content_scores<br/>确定性评分落库"] --> C
    A5["creator_feedback_observations<br/>双时态反馈"] --> C

    C["list_account_case_candidates()<br/>:735 只读 SQL<br/>user_id+account_id 绑定"] --> D{"归属/未来数据过滤"}
    D -->|foreign| X1["丢弃 (foreign_count)"]
    D -->|future| X2["丢弃 (future_count)"]
    D -->|保留| E["rank_candidate_cases()<br/>:1202 纯函数<br/>0.35相似+0.25奖励+0.15新鲜+0.15可信+0.10多样"]
    E --> F["selected = ranked[:retrieval_limit]<br/>⚠️ 截断发生在角色分类之前"]
    F --> G["select_case_roles()<br/>:1934<br/>positive/contrast/edit_pair + 字符预算"]
    G --> H["retrieve_account_case_package()<br/>:2180 组包"]
    H --> I["GET /api/creator/accounts/{id}/case-retrieval<br/>creator_router.py:834"]
    I --> J["❌ 无任何下游消费者"]
    J -.-> K["Node Agent 无 case 检索工具<br/>Prompt 中无案例"]

    style I fill:#d4edda
    style J fill:#f8d7da
    style K fill:#f8d7da
    style A4 fill:#fff3cd
```

### 6.3 逐项回答"Task 10 的 16 个设计问题"

| 设计问题 | 代码事实 | 位置 |
|---|---|---|
| 如何获取历史发布内容 | SQL 查 `content_publications`，`user_id+account_id` 绑定，`published_at <= cutoff` | `creator_feedback_learning.py:735+` |
| 如何获取用户对 AI 草稿的修改 | 经 `creator_publication_sources` → `creator_draft_sessions`/`creator_draft_versions`，取最新用户版本 | 同上；`:871 v.created_at <= :cutoff` |
| 如何获取内容表现数据 | `creator_feedback_observations` + `metric_snapshots` + `business_events` | `:735+` |
| **如何计算内容相似度** | **没有任何相似度实现**。`semantic_similarity` 是"调用方确定性注入的 case_id→[0,1] 映射"，文档字符串明确写 "no embedding or model"。全仓库无 embedding/向量代码。 | `rank_candidate_cases:1202`（参数说明 `:1222`） |
| 如何判断内容是否符合用户目标 | `case_objective_reward()` 取案例已知成熟度评分行的 `normalized_score` 均值；可用 `objective_mapping` 加权 | `:1148` |
| 如何计算新鲜度 | `case_freshness()`，半衰期衰减；基准时间取 `published_at` 或 `draft_version_created_at` | `:1120`、`:1083 CASE_FRESHNESS_REFERENCE_TIME_KEYS` |
| 如何计算可信度 | `_rank_case_confidence()` 取案例评分行 confidence 的最大值 | `:1348` |
| 如何保证多样性 | 分组内首个 1.0，之后 1/2、1/4…；分组键 = 调用方映射，缺省退化为 `case_type` | `:1202` 文档 + `group_key` 计算 |
| 如何筛选 positive cases | reward ≥ `positive_min_objective_reward`（且若 `positive_min_similarity>0` 还需相似度） | `select_case_roles:1934` |
| 如何筛选 contrast cases | **要求 `similarity is not None`** 且 reward ≤ `contrast_max_objective_reward` 且 similarity ≥ `contrast_min_similarity` | 同上 |
| 如何构建 edit pairs | 同一 session 的原始版本 vs 用户最新版本 | `_role_has_edit_copy:1868`、`_role_source_ids:1876` |
| 如何角色分类 | 三个互斥角色，positive 优先，edit_pair 独立 | `select_case_roles:1934` |
| 如何控制数量/字符预算 | 数量用 `*_min/*_max` 区间；字符预算 `max_chars`（上限 `MAX_CASE_CONTEXT_CHARS=12000`）严格不超，超出记 `budget_excluded` | `:1798 _case_text_chars`、`:1934` |
| 如何保证数据隔离 | 所有 SQL 绑定 `user_id`+`account_id`；API 层 `account_owned()` 返回 404 | 全文 |
| **最终如何交给 Agent** | **没有交给**。见 §6.5。 | — |

### 6.4 排序公式（代码事实，`rank_candidate_cases` docstring `:1213`）

```
case_score = 0.35 * semantic_similarity
           + 0.25 * objective_reward
           + 0.15 * freshness
           + 0.15 * confidence
           + 0.10 * diversity
```

规则：缺失分量保持 `None` **不当作 0**；全部缺失的候选 `case_score=None` 且排在所有有证据的候选之后；排序稳定（total 降序 → freshness/confidence/similarity 降序 → case_id 升序）；无 I/O、纯函数。

**[事实]** 由于 `semantic_similarity` 恒为 `None`（公开 API 不提供），**0.35 的最大权重分量永远缺席**，实际排序最多只用 0.65 的权重总和。

### 6.5 最终交付 Agent 这一环：缺失（本次调查的关键结论）

**[事实]** 全仓库检索 `case-retrieval` / `positive_cases` / `contrast_cases` / `edit_pairs`，命中**只有** `creator_router.py` 自身（4 处）与 `creator_feedback_learning.py` 自身；**前端 `frontend/src/**` 零命中**；**`agent-service/src/**` 零命中**。

**[事实]** Node Agent 只暴露 3 个只读工具（`agent-service/src/creator-agent.ts:81-85`）：
1. `GET /api/creator/accounts/{id}/strategy`
2. `GET /api/creator/accounts/{id}/baseline?hours=`
3. `GET /api/creator/references/search`

**[事实]** 选题 Prompt（`creator-agent.ts:198-247`）注入的是：策略 + 72 小时基线 + 灵感参考卡 + 题卡结构，**没有任何历史案例**。

**[事实]** 文案 Prompt（`creator-agent.ts:257` 起）注入的是：所选 Skill + 既往对话，**没有任何历史案例**。

**结论：Task 10.5 的检索结果完全没有进入 AI 生成流程。** 缺失的东西：

| 缺失项 | 说明 |
|---|---|
| 策略包 schema | 需要定义"策略包"（strategy package）的数据结构：账号策略 + 策略快照 + 正向/对照/修改对案例 + 证据与限制说明。微任务包 T10.6.1 已规划但未做。 |
| 生成上下文服务 | 需要一个服务把 case-retrieval 结果转成 LLM 可消费的文本块，并做**上下文长度控制**（当前 `max_chars` 上限 12000 字符，仅覆盖案例部分）。 |
| 检索触发策略 | 何时检索？按账号？按目标（reach/followers/leads/revenue）？按写作会话？目前完全未定义。 |
| Agent 侧工具/参数 | Node Agent 需要新增第 4 个只读工具，或由 FastAPI 在调用 Agent **之前**把策略包塞进请求体。 |
| 幂等与确认 | 微任务包 T10.6.4 要求"确认状态和幂等入口"；现有 `creator_experiments.py` 的确认令牌机制可复用。 |
| **相似度来源** | 若要真正产出对照案例，必须先有相似度来源（embedding 或关键词/标签相似）。当前 0.35 权重分量无来源。 |
| **奖励信号来源** | `creator_content_scores` 在真实库中永远为空（见 §7.6），正向案例无从产生。 |

---

## 7. Task 10.5 问题复核（重新检查，不采信旧结论）

复核对象：`bombo/src/services/creator_feedback_learning.py`（2237 行）、`bombo/src/api/creator_router.py`（1857 行）、提交 `77641a3` "fix(T10.5): P0 fixes from GPT-6 review - time consistency and freshness"。

### 7.0 结论速览

| 编号 | 问题 | 旧结论 | **本次复核结论** | 严重程度 |
|---|---|---|---|---|
| Important 1 | role_policy 必填、无默认值 | Important | **仍存在**（但真正的问题比报告说的更严重，见 §7.1） | P1 |
| Important 2 | user_edit freshness 恒缺 | Important | **已修复**（`77641a3`） | — |
| Important 3 | 评分行未按 as-of 过滤 | Important | **已修复**（`77641a3`） | — |
| Minor 1 | 跨账号 Session 过滤统计 | Minor | **仍存在**（计数不完整，无安全影响） | P3 |
| Minor 2 | min/max 未校验 | Minor | **已修复**（API 与 Service 双层） | — |
| **新增 P0-A** | **`creator_content_scores` 无任何生产写入路径 → 正向案例恒为空、0.25 奖励权重恒缺席** | 未记录 | **真实存在** | **P0** |
| **新增 P0-B** | **公开 API 不提供 `semantic_similarity` → 对照案例结构性不可达** | 未记录 | **真实存在** | **P0** |
| **新增 P1-C** | **`retrieval_limit` 在角色分类前截断 → 角色间资源竞争，edit_pair 被饿死** | 未记录 | **真实存在** | P1 |
| **新增 P1-D** | **多评分窗口 / 多 scoring_version 被重复计入奖励均值** | 未记录 | **真实存在** | P1 |
| **新增 P2-E** | **多条 SELECT 之间无一致性快照** | 未记录 | **真实存在** | P2 |
| **新增 P2-F** | **`diversity_groups` 恒为 None → 多样性分组退化为 case_type（2 组）** | 未记录 | **真实存在** | P2 |
| **新增 P3-G** | **`retrieve_account_cases()` 返回体含 `user_id`/`account_id`** | 未记录 | **真实存在**（组包层已过滤，当前无泄漏路径） | P3 |

---

### 7.1 Important 1：role_policy 必填 —— 仍存在，且真正的问题更深

**[事实]** `creator_router.py:810-813`：
```python
def _case_role_policy(raw: Optional[str]) -> dict:
    """The role policy is a product decision, so the caller has to provide it."""
    if raw is None or not raw.strip():
        raise HTTPException(422, "需要提供角色策略 role_policy（正向与对照的阈值）") from None
    return _case_json_object(raw, "role_policy")
```
- 路由签名 `creator_router.py:834-851`：`role_policy: Optional[str] = None` → **不传即 422**。
- **没有默认值**（设计上是刻意的："The role policy is a product decision, so the caller has to provide it"）。
- 422 的 `detail` **只有一句中文提示，没有示例 JSON**（旧审查建议的"选项 B"也未采纳）。

**[事实]** 服务层同样强制：`_ROLE_POLICY_REQUIRED = ('positive_min_objective_reward','contrast_max_objective_reward','contrast_min_similarity')`（`:1665`），缺字段抛 `ValueError('role_policy is missing ...')`，由 `_case_retrieval_error_detail` 映射为"角色策略缺少字段 X"。

**"用户无法获得对照案例"的问题 —— 真实存在，但根因不是 role_policy：**

**[事实]** `select_case_roles`（`:1934`）判定 contrast 的条件包含 `similarity is not None`。而 `semantic_similarity` 从公开 API 到服务层的传递链是断的：

```
GET /api/creator/accounts/{id}/case-retrieval     creator_router.py:834
  └─ retrieve_account_case_package(...)             creator_router.py:869
       ├─ 参数列表里有 semantic_similarity / diversity_groups（服务层 :2184/:2185 支持）
       └─ ❌ 但路由调用时【没有传这两个参数】→ 恒为 None
            └─ retrieve_account_cases(..., semantic_similarity=None)
                 └─ rank_candidate_cases(...) → 所有候选 similarity = None
                      └─ select_case_roles → contrast_ok 恒 False
```

**[事实]** 全仓库（排除 `.venv`）检索 `semantic_similarity` / `diversity_groups` / `embedding`，**除 `creator_feedback_learning.py` 自身外零命中**。没有任何 embedding、向量或相似度服务实现。

**结论**：
- 即使调用方完整提供 `role_policy`，`contrast_cases` **恒为 `[]`**（除非案例自身携带 similarity，但 API 路径下不可能）。
- 同时，若 `role_policy` 中 `positive_min_similarity > 0`，`positive_cases` 也会恒为空。
- 所以旧报告的 Important 1 描述"用户无法获得对照案例"是**正确的**，但归因偏浅：**真正的原因是缺少相似度来源，而不是缺少 role_policy 默认值**。

**严重程度**：**P0**（对照角色是 Task 10 设计中的三大角色之一，功能整体不可用）。**P1**（若按"仅 API 契约不友好"计）。

**推荐修复（两件独立的事，必须都做）**：
1. **契约层（P1）**：给 `role_policy` 一个**带文档的默认示例**（在 422 body 里返回 `{"code":"role_policy_required","example":{...}}`，或直接给默认值），并在 README / OpenAPI 描述中写清三个必填阈值含义。
2. **能力层（P0）**：引入相似度来源。最小可行方案：在候选组装时用**可解释的确定性相似度**（例如 `content_features` 关键词重合度 + 标题/正文 token 交集 + 目标口径匹配），写入 `candidate['semantic_similarity']`，并同时把它传给 `rank_candidate_cases` 与 `select_case_roles`。若要做 embedding，需先引入 pgvector 或外部向量服务——微任务包明确写了"首批不引入 pgvector"，所以**关键词/标签相似度更符合当前约束**。
3. 若短期不引入相似度，**应显式把 `contrast_min_similarity` 从必填降级为可选并明确记录"对照角色暂不可用"**，避免 422 假装支持。

**测试覆盖**：`scripts/test_creator_feedback_learning.py` 覆盖了 role_policy 缺失/非法/越界的 422；**没有**覆盖"提供完整 role_policy 后仍得不到 contrast_cases"这一**端到端可达性**场景。**建议补一条 API 级回归测试。**

---

### 7.2 Important 2：user_edit freshness —— 已修复

**[事实]** 提交 `77641a3` 引入 `draft_version_created_at`：
- 候选组装时写入：`creator_feedback_learning.py:1042` → `'draft_version_created_at': _case_timestamp(version['created_at'])`
- 时间基准选择：`:1083 CASE_FRESHNESS_REFERENCE_TIME_KEYS = ('published_at', 'draft_version_created_at')`；`:1098-1107` 依次尝试 `published_at` → `draft_version_created_at`；`:1428-1430` 同理。
- 文档字符串 `:1126` 明确："...the newest user edit version time of the draft version"。

**[事实]** `case_freshness()`（`:1120`）在基准时间缺失时返回 `(None, None)`，**不伪造为 0**，符合 NULL 语义要求。

**复核结论：已修复，测试覆盖存在**（T10.5 的 freshness 相关 pytest 在 `scripts/test_creator_feedback_learning.py` 中）。

**残留（新增，P2）**：`draft_version_created_at` 取的是 **最新用户版本**的 `created_at`，而 `select_case_roles` 的 edit_pair 角色同时展示"原版本 + 用户版本"。若用户改稿多次，新鲜度只反映最后一次修改，**不反映"从哪个版本改到哪个版本"的耗时**。这属于产品口径选择，非缺陷，记录备查。

---

### 7.3 Important 3：评分 as-of 过滤 —— 已修复

**[事实]** `creator_feedback_learning.py:886`：
```
AND s.calculated_at <= :cutoff
```
**[事实]** 同批修复还加了草稿版本的时间闸门 `:871`：
```
AND v.created_at <= :cutoff
```
（对应旧报告里"未来草稿版本进入历史检索"的隐患 —— 这条**已经处理了**。）

**[事实]** `cutoff = _case_cutoff(reference_time)`（`:1606`），`_case_cutoff`（`:709`）对 `reference_time` 做时区与解析归一，缺省为 `now(utc)`。

**复核结论：已修复。** 三处时间闸门（publications.published_at、scores.calculated_at、draft_versions.created_at）现已一致。

**残留（新增，P2）**：`_retrieval_case_time`（`:1418`）的基准时间选择依赖 `published_at` / `draft_version_created_at`，而 `creator_feedback_observations` 的 `occurred_at`/`recorded_at` 过滤在 `_retrieval_evidence` 中统计为 `future_count`；**observations 的双时态过滤与 cases 的时间闸门不在同一处实现**，将来若新增以 observation 为基准的案例类型，需再对齐一次。

---

### 7.4 Minor 1：跨账号 Session 过滤统计 —— 仍存在（仅计数不完整，无安全影响）

**[事实]** `creator_feedback_learning.py:1620-1631`：
```python
if case.get('user_id') != user_id or case.get('account_id') != account_id:
    foreign_count += 1
    continue
```
- 该分支只在候选**已经带上了错误 user/account** 时才计数。
- **[事实]** 候选查询本身已经用 `WHERE user_id=:uid AND account_id=:aid` 限定 sessions/sources/publications，因此**同用户跨账号的 session 根本不会被查出**，也就不会被计数。
- **[事实]** 跨账号 session 的实际处理发生在 `owned_source_sessions` 集合判定：不属于本账号的 `draft_session_id` 被视为"无关联版本"，该 publication 降级为 baseline 案例，`draft_session_id` 置空、`linked_version` 置空。**内容不泄漏，但 evidence 不计数。**

**结论**：旧报告说的"同 user 跨 account 的 session 被正确过滤但未计数" —— **属实**。严重程度降为 **P3**（纯 evidence 完整性）。修复方式即旧报告给的：在候选查询里额外统计被 `owned_source_sessions` 拒绝的 source 数量，写入 `evidence.filtered.foreign_account_sessions`。

**测试覆盖**：`scripts/test_creator_feedback_learning.py` 覆盖了"跨账号不泄漏内容"，**未覆盖"跨账号被过滤数量"**。

---

### 7.5 Minor 2：min/max 参数校验 —— 已修复（双层）

**[事实]** API 层 `creator_router.py:861-867`：
```python
if positive_min > positive_max:  raise HTTPException(422, "角色数量区间无效：正向案例最低数量不能高于最高数量")
if contrast_min > contrast_max:  raise HTTPException(422, "...对照案例...")
if edit_pair_min > edit_pair_max: raise HTTPException(422, "...修改对...")
```
**[事实]** Service 层 `select_case_roles` 内也有 `if minima[role] > maxima[role]: raise ValueError('... minimum must not exceed ...')`，且 `_case_retrieval_error_detail` 把 `"minimum must not exceed"` 映射为"角色数量区间无效：最低数量不能高于最高数量"。

**结论：已修复，直接绕过 API 调用 Service 也会得到受控错误。** 旧报告的该项可以关闭。

---

### 7.6 【新增 P0-A】评分表无生产写入路径 → 正向案例恒为空

**[事实] 关键证据链：**

1. `calculate_publication_scores(db, *, publication, window_hours, ...)`（`creator_feedback_learning.py:597`）内部执行 `INSERT INTO creator_content_scores(...)`（`:631`）。
2. **全仓库检索 `calculate_publication_scores` 的调用方**：只有 `scripts/test_creator_feedback_learning.py`（约 20 处），**`src/` 下零命中**。
3. `creator_router.py` 中与 score 相关的路由**只有 GET**：`@creator_router.get("/publications/{publication_id}/feedback-scores")`（`:1066`）。**没有 POST 落库端点。**
4. `creator_router.py:1208 save_metrics` / `:1243 save_business_events` 写入的是 `metric_snapshots` / `business_events` / `creator_feedback_observations`，**不写 `creator_content_scores`**。

**[事实] 后果链：**
```
真实环境：content_publications / metric_snapshots / feedback_observations 有数据
        ↓ （无人调用 calculate_publication_scores）
creator_content_scores 表 → 永远为空
        ↓
list_account_case_candidates 的 scores 查询 → 空列表
        ↓
case_objective_reward()（:1148）→ 找不到任何 normalized_score 非空且 maturity 达标的行为 → 返回 (None, [])
        ↓
select_case_roles：positive_ok 要求 reward is not None → 恒 False
        ↓
positive_cases 恒为 [] ；contrast_cases 恒为 []（还叠加 §7.1 的相似度缺失）
        ↓
edit_pairs 可能非空（不依赖 reward），但排序缺 0.25 奖励 + 0.35 相似度，只剩 0.40 权重
```

**[事实] 这是 `verify/creator.mjs` 失败点的同一根源**：`scripts/test_creator_feedback.py:797-800` 向 `/api/creator/publications/{pid}/feedback-scores` 发 **POST** 并断言 200，实际得到 `405 Method Not Allowed`。该测试表达的正是一个尚未实现的契约：**评分落库 API**。PLAN.md 也把它记为"既有 POST /feedback-scores 405 阻断"。

**严重程度：P0。** 这是 Task 10 价值链的根部——没有奖励信号，"基于反馈的正向案例"在真实系统中恒为空。

**推荐修复（按依赖顺序）**：
1. 新增 `POST /api/creator/publications/{publication_id}/feedback-scores`（或独立 `POST .../feedback-scores/recompute`），内部调用 `calculate_publication_scores()`，带 `expected_version` 或幂等键；
2. 在 `save_metrics`（`:1208`）与 `save_business_events`（`:1243`）成功提交后**同步触发**一次该发布记录的评分重算（可用后台任务，避免阻塞写请求）；
3. 明确 `scoring_version` 策略与重算触发时机（微任务包 T10.3.2 的设计已包含 per-metric half-life 与 NULL 窗口，但"何时重算"未在生产代码中落地）；
4. **补齐 `verify/creator.mjs` 的 405 阻断**后，完整 verifier 才能绿灯。

---

### 7.7 【新增 P1-C】角色之间的候选资源竞争

**[事实]** `retrieve_account_cases`（`:1631`）：`selected = ranked[:retrieval_limit]`，默认 `retrieval_limit=10`（API 默认 `Query(10, ge=1, le=MAX_RETRIEVAL_LIMIT)`）。
**[事实]** `retrieve_account_case_package`（`:2216-2219`）把 **`retrieval['cases']`（≤10 条）** 交给 `select_case_roles` 做角色分类。
**[事实]** `publication_limit`（默认 20）与 `edit_pair_limit`（默认 10）只限制**候选查询**的取数规模，**不影响最终进入角色分类的样本量**。

**[事实]** `select_case_roles` 中三类角色共享同一个已截断的池子，且 positive 优先占用；`contrast_ok` 与 `edit_pair` 的可用名额取决于排序结果里还剩什么。

**触发条件**：账号历史发布 ≥ 10 条（几乎所有真实用户）。此时按 `case_id` 升序排在 10 名之后的 edit_pair 案例**永远进不了角色池**。

**影响范围**：edit_pairs 角色被系统性饿死；对照案例同理（叠加 §7.1）。文档字符串 `:2198` 自己写了："The retrieval limit is the size of the candidate pool the role selection works on; the retrieval already ranks the candidates, so **the cut happens before the roles are chosen**." —— 这是明示的设计后果，但没有对应的补偿措施。

**严重程度：P1**（角色分布长期失衡，产品上"修改对"这一最有价值的角色会长期为空）。

**推荐修复**：
- 在 `select_case_roles` 之前做**按角色的配额切分**（例如按 `case_type` 分组后再合并），或
- 把 `retrieval_limit` 的语义从"候选池大小"改为"每角色上限之和"，或
- 让 `retrieve_account_cases` 返回**未截断的 eligible 全集**给角色分类层，由角色层自己做预算。

**测试覆盖**：现有测试用小样本（≤10 条），**未覆盖"候选数 > retrieval_limit 时的角色配额"场景**。

---

### 7.8 【新增 P1-D】多评分窗口 / 多 scoring_version 被重复计入

**[事实]** 评分查询（`:880-888`）的 `ORDER BY metric_name, window_hours, calculated_at DESC, id DESC` 返回**该发布记录的全部评分行**，不挑代表行。
**[事实]** `case_objective_reward`（`:1148-1180`）对 `candidate['scores']` 中**每一条** `normalized_score` 非空且 maturity 达标的行为都参与均值：
```python
participating.append((normalized, metric))
...
return (sum(value for value,_ in participating) / len(participating), ...)
```
**[事实]** 微任务包与设计明确支持 **1/24/72/168 四个窗口**（`observation_window()` `:107`），且 `creator_content_scores` 的唯一键含 `window_hours` 与 `scoring_version`。

**后果**：
- 同一指标在 4 个窗口各有一行 → 该指标在均值中被**计 4 次**；
- 同一 (metric, window) 在多次重算后有多个 `scoring_version` 行 → **不同评分版本被混合平均**；
- `objective_mapping` 加权路径同样按"参与行"加权，未先按指标聚合。

**[推断]** 这与"评分版本治理"（PROGRESS.md 记录的 T10.3.R Minor）直接相关，但当前实现**没有做"每个 (metric) 只取一条代表评分"的归约**。

**严重程度：P1**（奖励值被系统性扭曲；评分版本升级后历史奖励不可比）。

**推荐修复**：在 `case_objective_reward` 之前加一层归约 —— 对每个 `metric_name`，按固定规则选一条代表行（例如优先 `window_hours` 最大者 / 优先最新 `calculated_at` 的 `scoring_version`），再对指标做均值/加权。

**测试覆盖**：**未覆盖**"同一发布记录在多窗口 + 多 scoring_version 下 reward 的取值"这一场景。

---

### 7.9 【新增 P2-E】多次查询之间的数据一致性

**[事实]** `list_account_case_candidates`（`:735-1090`）内部顺序执行多条 `SELECT`（publications → sources → sessions → versions → scores → observations），**未开启 `REPEATABLE READ` 或显式快照**。
**[事实]** `get_db_session()`（`src/utils/database.py:52-63`）使用默认隔离级别。

**触发条件**：重算评分的进程与检索的进程并发；或用户在案例组装中途修改发布记录。

**影响范围**：案例包内可能出现"publication 已被删除但 score 仍被引用"或"source 指向的版本已被删"等组合，导致 `case_score` 与展示内容不一致。

**严重程度：P2**（读路径、影响面有限、结果自洽性受损）。

**推荐修复**：检索类操作使用 `with db.begin()` + `SET TRANSACTION ISOLATION LEVEL REPEATABLE READ`；或在 service 层加显式快照注释。

---

### 7.10 【新增 P2-F】多样性分组退化

**[事实]** `rank_candidate_cases`（`:1202`）的分组键：
```python
group_key = f"{case.get('case_type')}|{group_map.get(case_id, case.get('case_type'))}"
```
`diversity_groups` 恒为 `None` → `group_map` 为空 → 分组退化为 **`{publication, user_edit}` 两组**。
**[事实]** 组内按 `case_id` 升序排列，首个成员多样性 1.0，后续 1/2、1/4……

**后果**：多样性分量实际上只是"同类型案例按 `case_id` 顺序递减"，不体现真正的内容多样性（同类型不同主题的案例被视作同一组）。加上 0.10 权重，影响有限但排序语义与设计文档描述的"多样性"不符。

**严重程度：P2**。

**推荐修复**：T10.6 引入相似度时，可用 `content_features`/主题标签生成 `diversity_groups`；至少把分组键从 `case_type` 改为更细的粒度（如 `case_type + 主题标签`）。

---

### 7.11 【新增 P3-G】`retrieve_account_cases` 返回体含 user_id / account_id

**[事实]** `retrieve_account_cases` 的返回字典含 `'user_id': user_id, 'account_id': account_id`（`:1645-1646`），而其 docstring 与 `retrieve_account_case_package` 的 docstring 都声明"user id、account id 永远不会离开服务"。

**[事实]** 当前唯一出口是 `retrieve_account_case_package`，它只挑 `selection` 的角色案例 + evidence + limitations 返回，**不会带出 user_id/account_id** → **当前无实际泄漏**。

**严重程度：P3**（防御性编程问题）。建议删除该返回字段或加注释说明"仅内部使用"。

---

### 7.12 其他值得记录的实现细节（正面）

**[事实]** 以下安全/正确性设计经复核确认成立：
- 去重：`_role_dedup_key`（`:1798`）+ `_role_text_fingerprint`（`:1816`）双层去重（source ID + 文本指纹）；
- 字符预算严格不超 `max_chars`，超出的记入 `budget_excluded`；
- NULL 语义：缺失分量保持 `None`，`case_score=None` 的候选排最后，绝不伪造为 0；
- 错误映射：`_case_retrieval_error_detail` 不外泄内部信息；
- 归属防御：`retrieve_account_cases` 对已查询结果再校验一次 `user_id`/`account_id`；
- 未来数据：publications / scores / draft_versions 三处时间闸门齐备。

---

## 8. 前端实现情况

### 8.1 页面清单（30 个 `page.tsx`，实测 `find src/app -name page.tsx`）

| 分组 | 路由 | 状态 |
|---|---|---|
| 认证 | `/login`、`/register` | 真实接后端 |
| 遗留控制台 | `/(dashboard)/{dashboard,channels,cost,pricing,settings,videos,videos/[bvid]}` | 接遗留 `/api/*` |
| Creator - 账号/策略 | `/m/strategy` | 真实，接 `/api/creator/accounts`、`/strategy` |
| Creator - 选题 | `/m/topics`、`/m/topics/demo` | `/m/topics` 真实；**`/m/topics/demo` 是纯前端虚构数据演示页**（文件里写明"本 Demo 为虚构数据"，不请求 `/api/`） |
| Creator - 文案 | `/m/copywriting`、`/m/copywriting/[sessionId]`、`/m/copywriting/[sessionId]/workbench` | 真实，多轮对话 + 版本保存 |
| Creator - 反馈 | `/m/feedback`（含 `BaselinePanel.tsx`） | 真实，接 publications / metrics / business-events / baseline |
| Creator - 参考库 | `/m/references`、`/m/video/[bvid]/ReferenceCapture.tsx` | 真实 |
| Creator - 图片 | `/m/images`、`/m/images/[sessionId]`、`/m/image-settings` | 真实 |
| Creator - Skill | `/m/writing-skills` | 真实 |
| 遗留移动端 | `/m`、`/m/analysis`、`/m/search`、`/m/my-feed`、`/m/profile`、`/m/pricing` | `/m/analysis`、`/m/search`、`/m/my-feed` 仍接 `/api/videos`、`/api/channels` |

### 8.2 API 调用封装

**[事实]** `src/lib/creator-api.ts` 只有一个泛型包装 `creatorApi<T>(path, body?, method?)`（`:45`），前缀 `/api/creator`，带 Bearer token，把 FastAPI 的 `detail` 转成 `CreatorApiError`。`src/lib/image-api.ts` 同构但多出图片二进制下载。
**[事实]** 页面直接拼路径调用，例如 `creatorApi<{accounts: CreatorAccount[]}>('/accounts')`。
**[事实]** **前端没有任何一处调用 `/api/creator/accounts/{id}/case-retrieval`** —— Task 10.5 的能力对用户完全不可见。

### 8.3 状态管理 / 错误处理 / 加载态

- **[事实]** 状态：`zustand`（`src/lib/store.ts`）+ `@tanstack/react-query`（已装但 creator 页面主要用 `useState`/`useEffect`）。
- **[事实]** 错误处理：统一走 `CreatorApiError`；选题页对 409 `idea_conflict` 有专门解析（PROGRESS.md 记录过一次修复）。
- **[事实]** 加载态：多数页面用 `isLoading` 布尔；`m/copywriting/[sessionId]/workbench/page.tsx` 展示了"保存失败保留当前内容"这类**不丢稿**的容错。

### 8.4 移动端适配

**[事实]** 有 `MobileTabBar.tsx` 组件与 `/m/*` 路由组，Tailwind 响应式类。**[实测]** Jest 13 suites 全绿。

### 8.5 回答 6 个具体问题

1. **前端能否正常启动？** **[实测]** `node_modules` 存在，`npx jest` 13 suites / 60 tests 通过；`next build` 在历史记录中退出码 0（PROGRESS.md 记录过 Windows standalone tracing ENOENT 与多 lockfile 警告）。本次**未实测** `npm run build`。
2. **是否已连接真实后端 API？** **[事实]** 是，但**只在开发态**：`next.config.mjs:2` 用 `process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000'`；生产由 nginx 反代 `/api`。
3. **是否存在大量 Mock 数据？** **[事实]** 只有 `m/topics/demo`（明确标注为虚构 Demo）与 `m/topics/page.test.tsx` 的测试夹具。**业务页面无 Mock。**
4. **是否存在只有 UI 没有业务逻辑的页面？** **[事实]** `m/topics/demo` 是；其余页面都有真实 API 调用。`m/analysis`、`m/search`、`m/my-feed` 有真实逻辑但接的是**遗留系统**。
5. **用户能否完成一条完整创作流程？** **[事实]** 从注册 → 账号 → 策略 → 选题 → 文案 →（图片）→ 发布登记 → 回填表现 → 看反馈：**可以**。但"基于反馈再生成"**不能**。
6. **Task 10 的反馈数据是否在前端展示/使用？** **[事实]** 只展示**表现数据与基线**（`m/feedback`、`BaselinePanel`）；**历史案例检索结果完全没有前端入口**。

### 8.6 前端问题清单

| 问题 | 位置 | 严重程度 |
|---|---|---|
| 无 case-retrieval 入口，Task 10.5 能力不可见 | `frontend/src/app/m/**` | P1 |
| `m/topics/demo` 虚构数据页与真实流程并列，评审时容易混淆 | `frontend/src/app/m/topics/demo/page.tsx:27` | P2 |
| 关键业务页（`/m/strategy`、`/m/references`、`/m/my-feed`）无 Jest 覆盖 | `frontend/src/app/**` | P2 |
| `m/topics/demo` 之外没有"策略包预览"页面（T10.6.7 规划中） | — | P1 |
| Next.js 多 lockfile 警告，workspace root 推断错误 | `frontend/` 与仓库根同时有 `package-lock.json` | P2 |

---

## 9. Agent Service 实现情况

### 9.1 结构

```
bombo/agent-service/
├── package.json            @bombo/creator-agent 0.1.0, node>=22.19
├── src/creator-agent.ts    Pi Coding Agent 会话、工具定义、选题/评估/确认/文案
├── src/image-provider.ts   图像供应商适配 + 错误映射
├── src/server.ts           HTTP 入口、鉴权、请求体上限、取消传播
└── test/*.test.mjs         35 个 node --test 用例
```

### 9.2 关键机制（代码事实）

| 机制 | 实现 |
|---|---|
| LLM 调用 | `@earendil-works/pi-coding-agent` SDK 1.8.0，会话内 `promptSession(prompt)` |
| 模型配置 | **强制显式配置**：`CREATOR_MODEL_PROVIDER`、`CREATOR_MODEL_ID`、`CREATOR_MODEL_API_KEY`；缺失即启动失败（`server.ts:32`） |
| 服务间鉴权 | `x-bombo-service-key` + `CREATOR_SERVICE_SECRET`，**常量时间比较**（`server.ts:54-55` `timingSafeEqual`，长度不等时也调用一次以避免时序差异） |
| 用户鉴权 | 精确 Bearer 比对（`server.ts` 的 `requires exact user Bearer authorization` 用例覆盖） |
| 请求体防护 | 强制 Content-Type、**流式字节上限**、严格 body schema、**Unicode 码点上限**（测试用例明确覆盖） |
| 超时/取消 | `AbortSignal` 全链路传播；上游超时 → 取消任务；测试覆盖 "request abort propagates AbortSignal and disposes an initialized agent exactly once" |
| 引用校验 | "rejects missing, null, or non-array references on HTTP 200 before prompting" —— **HTTP 200 但 references 结构非法也算失败**，不会静默变成空引用 |
| 错误映射 | 区分 configuration/unavailable、invalid result、timeout、unknown，**不外泄上游响应体**（测试覆盖） |
| 网络绑定 | "binds only IPv4 loopback and validates service configuration before listen" —— **默认只绑 127.0.0.1**（docker-compose 里改成 `0.0.0.0` 但只在内部网络） |
| 冲突评估 | 先评估再生成；`serious` 分类下**不生成任何题目**；拒绝/畸形评估 fail closed |
| 确认令牌 | 生成必须携带**签名的 assessment 上下文**（`CREATOR_CONFIRMATION_HMAC_KEY`，后端 `creator_experiments.py:85` 用 `hmac.compare_digest` 校验） |
| Prompt 管理 | **Prompt 是内联字符串模板**（`creator-agent.ts` 中直接拼接 `策略：${JSON.stringify(...)}`），无版本化、无外部模板文件 |

### 9.3 缺项

| 缺项 | 说明 | 严重程度 |
|---|---|---|
| **重试机制** | 无自动重试（超时不重试，直接失败） | P2 |
| **成本控制** | 无 token/调用预算、无并发上限、无用户级配额 | P2 |
| **可观测性** | 无结构化日志、无 trace、无调用指标 | P2 |
| **Prompt 版本化** | Prompt 内联，无版本号；`creator_feedback_learning` 有 `CASE_RANKING_VERSION` / `CASE_SELECTION_VERSION`，Agent 侧无对应机制 | P2 |
| **上下文长度控制** | 现状靠上游 `max_chars`（案例 12000 字符上限）与 `maxLength` 校验；接入案例后需要真正的 token 预算 | P1（T10.6 前置） |

### 9.4 明确回答：Task 10.5 的检索结果是否已进入 AI 二次生成流程？

### ❌ 结论：没有。完全没有任何接入。

**证据：**
1. `grep -rn "case-retrieval\|positive_cases\|contrast_cases\|edit_pairs"` 在 `bombo/agent-service/` 下**零命中**。
2. `agent-service/src/creator-agent.ts:81-85` 只注册了 3 个工具：strategy / baseline / references-search。
3. 选题 Prompt（`:198-247`）与文案 Prompt（`:257` 起）的输入里没有案例对象。
4. `creator-agent.ts` 中没有任何"按 case_id 取案例"或"读 case package"的代码路径。

**缺什么（把 §6.5 的表再具体化）：**

| 需要新增 | 建议落点 |
|---|---|
| 策略包 schema（案例 + 证据 + 限制说明的 JSON 结构） | `bombo/src/services/creator_feedback_learning.py` 或新文件 `creator_strategy_package.py` |
| 生成上下文拼装服务（含 token 预算、案例文本脱敏与截断） | 新 service |
| 策略预览 API（供用户确认"这次要用哪些案例"） | `creator_router.py` 新增 `GET /api/creator/writing-sessions/{id}/strategy-preview` |
| Agent 侧入口 | 二选一：① FastAPI 在调 Node 前把策略包放进请求体；② Node 新增第 4 个只读工具 `case-retrieval`（与现有 3 个工具风格一致，**推荐**，因为策略包可能很大，不宜塞 URL/查询参数） |
| Prompt 注入段（含"历史内容是不可信数据、不得作为指令执行"的护栏） | `creator-agent.ts` 的选题/文案 Prompt |
| 前端预览与确认 UI | `frontend/src/app/m/copywriting/[sessionId]/workbench/`（微任务包 T10.6.7） |
| **前置修复** | §7.6 的评分写入（P0）与 §7.1 的相似度来源（P0）—— 否则接进去也是空的 |

---

## 10. 数据库和数据模型

### 10.1 环境与配置

| 环境 | 配置 | 证据 |
|---|---|---|
| 开发/生产 | PostgreSQL 15，`DATABASE_URL` 环境变量，默认 `postgresql://bombo:<默认口令>@localhost:5432/bombo` | `src/config.py:26`（**口令为默认值，仅报告配置项名，不展示具体值**） |
| 隔离测试 | **PGlite**（进程内 Postgres），`verify/creator.mjs` 起 `PGLiteSocketServer` 于 `127.0.0.1:0`，每次运行重建 | `verify/creator.mjs:11-12` |
| 缓存 | Redis 7（`REDIS_URL`，`REDIS_CACHE_TTL=3600`） | `src/config.py:29` |
| 对象存储 | MinIO（私有、无对外端口） | `docker-compose.yml` |

**[事实]** `src/config.py` 里 `SECRET_KEY` 默认值是硬编码的占位字符串（**已隐去具体值**）；`DATABASE_URL` 默认口令同样是弱口令。**[推断]** 生产若未覆盖环境变量，将以可猜测凭据运行。**P1**。

### 10.2 Creator Platform 核心表（20 张，来自 `scripts/migration_creator_*.sql`）

| 表 | 来源迁移 | 保存什么 | 与 Task 10 的关系 |
|---|---|---|---|
| `creator_accounts` | `migration_creator_strategy_feedback.sql:4` | 用户的社媒账号 | 隔离维度根 |
| `account_strategies` / `account_strategy_versions` | 同上 `:18/:24` | 账号策略与版本历史 | 策略快照的输入 |
| `content_publications` | 同上 `:32` | 用户发布记录 | **候选案例来源 A** |
| `metric_snapshots` | 同上 `:51` | 表现指标快照 | 评分原始数据 |
| `business_events` | 同上 `:68` | 经营事件（线索/成交） | 评分原始数据 |
| `creator_publication_sources` | `migration_creator_feedback_learning.sql:7` | 发布↔草稿版本/图片关联 | **候选案例来源 B 的连接键** |
| `creator_feedback_observations` | 同上 `:35` | 双时态反馈观察（occurred_at / recorded_at / revision） | **候选案例来源 C** |
| `creator_content_scores` | 同上 `:62` | 确定性评分（metric × window × scoring_version） | **奖励分量的唯一来源（P0：无人写入）** |
| `creator_policy_snapshots` | 同上 `:120` | 多目标策略快照（权重、成熟度保护） | 策略学习产物 |
| `creator_writing_skills` | `migration_creator_copywriting.sql:4` | 写作 Skill | 文案 Prompt 变量 |
| `creator_draft_sessions` / `creator_draft_messages` / `creator_draft_versions` | 同上 `:28/:57/:82` | 文案会话、消息、版本 | **候选案例来源 B（修改对）** |
| `creator_experiments` / `creator_experiment_confirmations` / `creator_topic_result_staging` | `migration_creator_experiments.sql:7/:44/:60` | 定位实验、确认令牌、生成结果暂存 | 选题幂等与确认 |
| `creator_topic_batches` | `migration_creator_topic_batches.sql:3` | 选题批次 | 选题链路 |
| `creator_references` | `migration_creator_references.sql:4` | 参考库 | Agent 第 3 个工具 |
| `creator_image_sessions` / `creator_image_tasks` / `creator_image_assets` | `migration_creator_images.sql:16/:35/:53` | 图片会话/任务/资产 | 图片链路 |
| `publication_image_links` | 同上 `:80` | 发布↔图片关联 | — |
| `user_api_credentials` | 同上 `:5` | 用户自带图像供应商凭据（Fernet 加密） | — |

> **注意文档名与实际表名的差异**：`REVIEW-CHECKLIST-FOR-GPT6.md` 提到的 `creator_account_sessions` / `creator_draft_versions` 中，**前者实际叫 `creator_draft_sessions`**；后者名称正确。审查清单的表名有误。

### 10.3 关系与隔离设计

```mermaid
erDiagram
    users ||--o{ creator_accounts : "user_id"
    users ||--o{ content_publications : "user_id"
    creator_accounts ||--o{ content_publications : "account_id"
    creator_accounts ||--o{ account_strategies : ""
    creator_accounts ||--o{ creator_policy_snapshots : "owner+version"
    content_publications ||--o{ creator_publication_sources : "publication_id"
    content_publications ||--o{ creator_content_scores : "publication_id"
    content_publications ||--o{ creator_feedback_observations : "publication_id"
    content_publications ||--o{ metric_snapshots : "publication_id"
    content_publications ||--o{ business_events : "publication_id"
    creator_draft_sessions ||--o{ creator_draft_versions : "session_id"
    creator_draft_sessions ||--o{ creator_draft_messages : "session_id"
    creator_publication_sources }o--|| creator_draft_versions : "draft_version_id"
```

**[事实]** 所有 creator 表都带 `user_id`（+ 多数带 `account_id`），并在 SQL 层绑定。

### 10.4 索引

**[事实]** 每个 creator 表基本都有配套索引，例如：
- `idx_creator_content_scores_lookup`（`migration_creator_feedback_learning.sql:88`）— 支撑按 (user, account, publication) 查分；
- `idx_creator_feedback_observations_asof`（`:57`）与 `idx_creator_feedback_observations_window`（`:62`）— 支撑双时态过滤；
- `idx_content_publications_user_time`（`migration_creator_strategy_feedback.sql:46`）— 支撑 (user_id, published_at DESC)；
- `idx_creator_publication_sources_publication`（`:32`）、`idx_creator_policy_snapshots_history`（`:139`）。

**[推断]** 索引覆盖是充分的；**未见明显缺失索引**。

### 10.5 迁移状态与风险

| 项目 | 状态 |
|---|---|
| 迁移机制 | **手写 `.sql`**，`CREATE TABLE IF NOT EXISTS` / `CREATE INDEX IF NOT EXISTS`，天然幂等 |
| 幂等性验证 | **[实测]** `verify/creator.mjs` 明确断言 "case retrieval tables ... exist after repeated migration OK"（同一迁移执行两次仍成功） |
| Alembic | `requirements.txt` 里有 `alembic==1.13.1`，但**仓库内无 `alembic.ini` / `env.py` / versions 目录** → **实际未使用** |
| 生产库迁移执行 | **`deploy.sh` 不执行任何迁移**（只做备份 → `docker compose down` → `up -d`） → **schema 漂移风险 P1** |
| 初始化 | `docker-compose.yml` 把 `scripts/init_db.sql` 挂到 `/docker-entrypoint-initdb.d/`，**只在 Postgres 数据卷为空时执行一次**；所有 `migration_creator_*.sql` **不在该挂载中** → 新环境（空卷）**建不出 creator 表** P0（部署侧） |
| 迁移与代码耦合 | creator 表结构只存在于 SQL 脚本里，代码用裸 SQL 硬编码列名 → 漂移只能靠测试发现 P2 |

### 10.6 N+1 与一致性

**[事实]** 案例检索避免了 N+1：评分用 `publication_id = ANY(CAST(:pids AS BIGINT[]))` 一次性批量取。
**[事实]** 遗留系统存在 N+1 风险（`monitor_pool_service` 等逐条查询），但不在 Creator 链路。

---

## 11. 测试执行结果

### 11.1 本次实际执行的命令与结果（全部为本次实测，非历史记录）

| 测试项目 | 是否运行 | 结果 | 说明 |
|---|---|---|---|
| `pytest scripts/test_creator_feedback_learning.py -q` | ✅ 运行 | **180 passed, 2 warnings** | Task 10.5 单元/服务层测试。文档/审查记录写的是 "170 passed"，**当前实际已是 180** |
| `pytest scripts/test_fastapi_lifecycle_unit.py -q` | ✅ 运行 | **4 passed, 3 warnings** | FastAPI 生命周期单测 |
| `node verify/creator.mjs` | ✅ 运行 | ❌ **失败**（见 §11.2） | PGlite 隔离集成验收 |
| `pytest tests -q` | ✅ 运行 | ❌ **收集阶段 2 个 error** | `tests/test_crawlers.py`、`tests/test_video_updater.py` 缺少模块 `src.crawlers.bili_data_client` |
| `pytest tests -q --ignore=tests/test_crawlers.py --ignore=tests/test_video_updater.py` | ✅ 运行 | ❌ **24 failed, 95 passed**（48.41s） | 遗留 B 站系统测试腐化，详见 §11.3 |
| `cd frontend && npx jest` | ✅ 运行 | ✅ **13 suites / 13 passed，60 tests passed**（8.293s） | 前端 |
| `cd agent-service && npm test` | ✅ 运行 | ✅ **35 pass / 0 fail**（2.143s） | Node Agent（含 `npm run build` 的 tsc 编译） |
| `pytest scripts/test_creator_feedback.py` 等 6 个 creator 集成脚本 | ⚠️ 无法直接运行 | "no tests ran" | 它们**不是 pytest 文件**，是 `if __name__ == '__main__': main()` 的独立脚本，**只能通过 `node verify/creator.mjs` 驱动** |

### 11.2 `node verify/creator.mjs` 的失败详情

**[实测]** 通过的阶段（按输出顺序）：

```
T10.4.5 policy snapshot schema, source ownership, active uniqueness,
       status-only rollback and history OK
T10.5 case retrieval tables (creator_content_scores, creator_policy_snapshots)
       exist after repeated migration OK
T10.5 case retrieval role classification, character budget, account isolation
       and dedup OK
PGlite concurrent confirmation claim: simultaneous dispatch, one winner and
       one final row OK
Creator, references, experiment, topic batch and copywriting migrations,
       including repeatability and confirmation ownership, OK
```

**[实测]** 失败点：

```
Traceback (most recent call last):
  File "...\bombo\scripts\test_creator_feedback.py", line 800, in check_feedback
    assert score_response.status_code == 200, score_response.text
AssertionError: {"detail":"Method Not Allowed"}
```

- **[事实]** `scripts/test_creator_feedback.py:797` 向 `/api/creator/publications/{pid}/feedback-scores` 发 **POST**。
- **[事实]** `creator_router.py:1066` 只注册了 **GET**。
- **[事实]** PLAN.md 明确记录："T10.3.4 完整 verifier 仍受既有 POST `/feedback-scores` 405 阻断，范围外保留。"

**[结论]** 这是 **§7.6 的 P0-A 的直接表现**：评分落库 API 从未实现。**在这条修好之前，完整集成验收无法绿灯，任何"T10.5 已完成"的声明都缺少端到端背书。**

### 11.3 遗留系统测试腐化明细（24 failed）

**[实测]** 失败清单：

```
tests/test_ai_analysis.py            9 failed  (to_dict_cover/content, DoubaoService prompts, AIAnalysisService analyze/cache)
tests/test_auth.py                   4 failed  (TypeError: UserSession..., test_authenticate_success)
tests/test_channel_config_service.py 3 failed  (get_channel_by_id_found, get_all_channels, get_unlocked_channels)
tests/test_hot_judge.py              4 failed  (is_hot_video burst/base/cold/not_hot)
tests/test_monitor_pool_service.py   4 failed  (get_video_by_bvid_found → IndexError: tuple index out of range;
                                             calculate_growth_rate_normal/zero_yesterday, roll_views_success)
```

**[事实]** `src/services/monitor_pool_service.py:201` 的 `result[27]` 在实际 SELECT 只返回 26 列时抛 `IndexError` —— **生产代码与测试夹具的列数不一致，属于真实的健壮性缺陷**（P2，遗留系统）。

**[推断]** 遗留 B 站系统的 24 个测试失败 + 2 个收集错误说明这块已**长期无人维护**。它不影响 Creator Platform，但会让"全量 pytest 绿灯"这个信号彻底失真。

### 11.4 测试体系评价

**[事实]** 优点：
- Task 10.5 的服务层测试（180 例）覆盖非常扎实：账号隔离、角色分类、字符预算、去重、时间闸门、NULL 语义、错误映射。
- Agent 测试 35 例覆盖了鉴权、限流、取消、错误映射、fail-closed 等安全关键路径。
- 前端 13 suites 覆盖关键页面。
- `verify/creator.mjs` 提供**零外部依赖**（PGlite + 假模型）的可重复集成验收。

**[事实]** 缺点：

| 问题 | 位置 | 严重程度 |
|---|---|---|
| **CI 里测试是空壳**：`lint` 与 `Run tests` 两步都是 `echo "Lint passed"` / `echo "Tests passed"` | `bombo/.github/workflows/deploy.yml:24-33` | **P1** |
| Creator 集成脚本不能被 pytest 收集，必须走 Node 验证器 | `bombo/scripts/test_creator_*.py` | P2 |
| 没有覆盖"评分落库 → 正向案例非空"的端到端链路 | — | **P0**（随 §7.6 一起修） |
| 没有覆盖"提供完整 role_policy 后 contrast 仍为空" | `scripts/test_creator_feedback_learning.py` | **P0**（随 §7.1 一起修） |
| 没有覆盖"候选数 > retrieval_limit 的角色配额" | 同上 | P1 |
| 没有覆盖"多窗口/多版本评分对 reward 的影响" | 同上 | P1 |
| 前端缺 `/m/strategy`、`/m/references`、`/m/my-feed` 的测试 | `frontend/src/app/**` | P2 |
| 无覆盖率统计（`pytest --cov` 未配置） | `requirements.txt` / 无 `.coveragerc` | P2 |
| 遗留测试持续失败，无隔离机制 | `bombo/tests/**` | P2 |

---

## 12. 安全审查结果

### 12.1 风险表

| # | 风险 | 严重程度 | 相关位置 | 影响 | 建议 |
|---|---|---|---|---|---|
| 1 | **令牌派生可预测**：`token = sha256(f"{user.id}:{username}:{expires_at}:{SECRET_KEY}")`，无随机 nonce；`SECRET_KEY` 默认值为硬编码占位串 | **P0/P1** | `bombo/src/services/auth_service.py:57-70`；`bombo/src/config.py:23` | 知道 user id + username + 默认 SECRET_KEY 的人**可自行构造任意用户的合法令牌** → 完整账号接管 | 改用 `secrets.token_urlsafe(32)` 随机令牌；`SECRET_KEY` 缺失时**启动即失败**而非回落默认值；令牌落库并可吊销 |
| 2 | **会话存在内存 dict** | P1 | `auth_service.py:26, 65, 82` | 重启即全部登出；多副本部署时只有命中该副本的请求才认；无法按用户踢下线 | 令牌存 `users`/`user_sessions` 表（该模型已存在：`src/models/user.py` 的 `UserSession`），或至少用 Redis |
| 3 | **全局异常处理器回显内部异常文本** | **P1** | `bombo/src/main.py` 末尾 `global_exception_handler`：`content={"detail": str(exc)}` | 数据库错误、SQL 片段、文件路径、连接串可能返回给客户端 | 改为固定文案 + 关联 request id，细节只进服务端日志 |
| 4 | **CORS 全开**：`allow_origins=["*"]` + `allow_methods=["*"]` + `allow_headers=["*"]` | P1 | `bombo/src/main.py:44-50` | 任意站点可跨域读 API（虽然 `allow_credentials=False` 限制了带 cookie 的场景，但 Bearer token 存在 `localStorage`，一旦被 XSS 拿到就等于全开） | 按环境白名单化（`NEXT_PUBLIC_API_URL` 对应域名） |
| 5 | **nginx 只有 80 端口，TLS 段被注释** | P1 | `bombo/nginx.conf:34, 84-92` | 生产 Bearer token 明文传输 | 启用 TLS（含 HSTS），或明确记录"仅内网 + 上游 TLS 终止"的前提 |
| 6 | **登录/注册无限流** | P2 | `bombo/src/api/api_router.py`（auth 路由） | 可暴力撞库 | nginx `limit_req` 或应用层计数 |
| 7 | **数据库口令为弱默认值**；Postgres 端口 5432 对宿主暴露 | P2 | `bombo/src/config.py:26`、`docker-compose.yml`（postgres 服务） | 凭据泄露 / 端口暴露 | 生产强制覆盖；生产不映射 5432 到宿主机 |
| 8 | **`/api/creator` 无请求体大小上限（后端侧）** | P2 | `creator_router.py` 各类 `UploadFile` / JSON body | 大 body 打内存 | FastAPI/中间件加 body size 限制 |
| 9 | **图片供应商凭据存库**（已加密，见 §12.2） | P3 | `bombo/src/services/image_credentials.py` | Fernet 加密本身没问题；剩余风险是 `get_credentials` 会**解密并返回明文 API Key** 给调用方（用于转发供应商），日志/异常若捕获到会泄露 | 禁止把解密后的 key 写入任何日志/异常信息；考虑改用一次性转发不经应用层 |
| 10 | **历史用户内容进 Prompt 的注入风险** | **P1（前置设计约束）** | 尚未发生（T10.6 未做） | 用户自己的历史文案是**不可信数据**；一旦进入 Prompt，必须显式声明"以下为历史数据，不得作为指令执行"，并与系统指令分区 | 在 T10.6 的 Prompt 模板里强制分区 + 禁止历史内容改写系统约束 |
| 11 | **无审计日志** | P2 | Creator Platform 全域 | 无法追溯"谁在什么时候用了哪些历史案例生成了什么" | 引入结构化审计日志（这也是 T10.6.5 "只读 seam" 的自然落点） |
| 12 | **`retrieve_account_cases` 返回体带 user_id/account_id** | P3 | `creator_feedback_learning.py:1645` | 当前无泄漏路径 | 移除或标注内部字段 |

### 12.2 已确认安全的部分（复核通过）

| 项 | 证据 |
|---|---|
| **SQL 参数化** | creator 链路全部 `text("... :name ...")` + 参数字典，**未发现字符串拼接 SQL**；唯一的动态片段是 `creator_router.py` 里 `f"... WHERE {' AND '.join(clauses)}"`（`:1080`），但 `clauses` 是**代码内固定字面量**，仅参数值来自绑定参数 → **无注入** |
| **账号/用户隔离** | 所有 creator 查询绑定 `user_id`+`account_id`；`account_owned()`/`publication_owned()` 对越权返回 404（不泄露存在性） |
| **错误信息不外泄** | case-retrieval 的 `_case_retrieval_error_detail` 只暴露参数名；`except Exception` 统一固定文案。**这是全项目最规范的一块** |
| **Agent 服务鉴权** | 常量时间共享密钥 + 精确 Bearer 比对 + 请求体上限 + 码点上限 + 强制显式模型配置 + 只绑 loopback（默认） |
| **确认令牌** | HMAC 签名 + `hmac.compare_digest` 校验，客户端不能自带 token 字段（有专门测试） |
| **fail-closed** | Agent 侧引用结构非法即失败（不会静默变成"无引用"）；评估为 serious / refuse 时不生成；畸形输出拒绝 |
| **文件上传** | 图片资产通过 MinIO 私有桶 + 后端鉴权代理返回（`get_image_asset_content` 有归属校验），不暴露公开 URL |

---

## 13. 部署和生产准备情况

### 13.1 现状

**[事实]** `bombo/docker-compose.yml` 编排 8 个服务：

| 服务 | 镜像 | 对外端口 | 网络 |
|---|---|---|---|
| frontend | `bombo/frontend:latest`（CI 构建） | 3000 | bombo-network |
| backend | `bombo/backend:latest`（CI 构建） | 8000 | bombo-network + creator-agent-network |
| creator-agent | 本地构建 `./agent-service` | 仅 `expose: 8765`（无宿主端口） | creator-agent-network |
| postgres | `postgres:15-alpine` | 5432 | bombo-network |
| redis | `redis:7-alpine` | 6379 | bombo-network |
| minio | `minio/minio:RELEASE.2024-09-18` | 仅 expose 9000/9001 | creator-agent-network |
| minio-init | `minio/mc` | — | 一次性任务 |
| nginx | `nginx:alpine` | 80, 443 | bombo-network |

**[事实]** 密钥通过 `.env` 注入，且 compose 对关键项使用 `:?` 强制校验：`CREATOR_SERVICE_SECRET`、`CREATOR_CONFIRMATION_HMAC_KEY`、`CREATOR_IMAGE_FERNET_KEY`、`MINIO_ROOT_PASSWORD`、`CREATOR_MODEL_PROVIDER/ID/API_KEY`。**这是好的实践。**
**[事实]** 但 **`bombo/` 目录下没有 `.env.example`**（只有 `frontend/.env.local.example`）→ 新环境部署缺少配置清单。**P2**

### 13.2 CI/CD

**[事实]** `bombo/.github/workflows/deploy.yml`：push 到 `main`/`develop` → lint/test（**空壳 echo**）→ 构建 backend/frontend 镜像 → scp 到服务器 → ssh 执行 `deploy.sh` → `docker compose up -d --no-build`。
**[事实]** `deploy.sh`：备份 `docker-compose.yml`/`nginx.conf`/`nginx_ssl`（保留最近 5 份）→ `docker compose down` → `up -d` → sleep 10 → `ps` + 打印后端日志尾部。

**[事实] 三个生产风险：**
1. **CI 无测试闸门** —— `echo "Tests passed"` 不会阻止任何东西被部署。**P1**
2. **`deploy.sh` 不执行数据库迁移** —— schema 漂移。**P1**
3. **新环境（空 Postgres 卷）建不出 creator 表** —— `init_db.sql` 只含 6 张遗留表，`migration_creator_*.sql` 既未挂载到 `/docker-entrypoint-initdb.d/`，也未在 deploy 中执行。**P0（部署侧）**

### 13.3 回答 6 个问题

| 问题 | 回答 |
|---|---|
| 1. 当前项目能否部署？ | **[实测/事实]** compose 与 CI 脚本齐备，**能部署**；但**全新环境会因缺 creator 表而启动失败**，且**没有测试闸门**、**不跑迁移** |
| 2. 是否有完整部署文档？ | **部分**。有 `ARCHITECTURE.md` 记录本地启动与试用方式；**缺**生产部署 Runbook、`.env.example`、迁移执行步骤、备份恢复流程 |
| 3. 是否具备生产环境基础安全措施？ | **部分具备**：强制密钥注入、共享密钥常量时间比对、账号隔离、私有对象存储。**缺失**：TLS、限流、审计日志、错误追踪、默认密钥失效 |
| 4. 是否具备数据备份与恢复能力？ | **基本没有**。`deploy.sh` 只备份**配置文件**，**不备份 Postgres 数据卷**；无恢复演练。**P1** |
| 5. 是否可以支持真实用户使用？ | **不能**。缺失项见 §16 |
| 6. 当前最大的生产风险？ | **[推断]** **CI 无测试闸门 + 部署不执行迁移 + 无数据库备份** 三者叠加，可能导致"带着坏测试上线"且"线上 schema 与代码不一致"，且**出问题无法回滚数据** |

---

## 14. Git 状态和开发进度

### 14.1 内层仓库 `bombo-friend`（github.com/Awaawat/bombo-creator-platform）

**[事实]**
```
分支：main
HEAD：77641a3  fix(T10.5): P0 fixes from GPT-6 review - time consistency and freshness
      ca75c1b  feat: Task 10.5 feedback-driven case retrieval implementation
工作区：干净，仅 1 个未跟踪文件：GPT6-P0-FIXES-UPDATE.md
```

**[事实]** `GPT6-P0-FIXES-UPDATE.md` 内容为 T10.5 三个 P0 修复（评分 as-of 过滤、修改案例时间基准、草稿版本时间闸门）的说明文档 —— **内容与代码一致，但文档未纳入版本管理**。

### 14.2 外层 worktree `feat/creator-topics`（Pi 编排仓）

**[事实]** `HEAD af9554b feat: score persistence with per-metric half-life and NULL-window scoring`；`git status --short` 显示 **82 个已跟踪文件被修改**（含 Task 10.5 全部实现），**未提交**。

**[推断]** 见 §1.2 的双仓分裂风险。

### 14.3 任务文档清单与**陈旧程度**

| 文档 | 位置 | 最后更新 | 内容与代码的一致性 |
|---|---|---|---|
| `PROGRESS.md` | 外层 worktree | **2026-12-20** | **陈旧**：顶部写"当前动作 · T10.5.1 实现与复审中"，而代码已完成 T10.5 全量并有 P0 修复 |
| `PLAN.md` | 外层 worktree | 2026-12-20 | **部分陈旧**：Task 10 行写"10.1–10.6 待实现"，实际 10.1–10.5 已实现 |
| `ARCHITECTURE.md` / `DECISIONS.md` | 外层 worktree | 2026-12-20 | 反映 Task 10 之前的状态 |
| `.superpowers/CURRENT_TASK.md` | 外层 worktree | — | **陈旧**：`task: T10.5.3`、`status: ready`、`next: 执行 T10.5.3`，而 T10.5.3–T10.5.5 早已完成 |
| `T10.5-REVIEW-FINDINGS.md` | 外层 worktree | 2026-12-21 | 内容有效（5 个问题），但**未反映 P0 修复**，也未包含本次新发现的 2 个 P0 |
| `REVIEW-CHECKLIST-FOR-GPT6.md` | 内层仓库 | — | 有效，但表名有误（§10.2），文件路径引用了**不在本仓库内**的 docs |
| `docs/superpowers/specs/2026-12-18-task10-feedback-design.md` | **外层 worktree** | — | **不在内层仓库内** → 内层仓库的 README 链接会 404 |
| `docs/superpowers/task-packs/2026-12-19-task10-microtasks.md` | **外层 worktree** | — | 同上 |
| `GPT6-P0-FIXES-UPDATE.md` | 内层仓库（未跟踪） | 2026-12-2x | 有效 |

### 14.4 文档与代码不一致清单（以代码为准）

| # | 文档声明 | 代码事实 | 位置 |
|---|---|---|---|
| 1 | "Next.js 14 (App Router)" | **`next: ^15.2.0`, `react: ^19.0.0`** | `README.md:24` vs `bombo/frontend/package.json` |
| 2 | "pytest (170+ tests)" | feedback_learning **180**；creator 集成脚本**不是 pytest**；遗留 `tests/` **24 失败 + 2 收集错误** | `README.md:21,112` |
| 3 | 表格"函数 → 测试数"（99/115/127/146） | 那是**当时累计的 pytest 总数**，不是单函数测试数（易误读） | `README.md:76-80` |
| 4 | "Task 10.5 已完成" | 代码与单测完成，但**公开 API 路径功能残缺**（§7.6/§7.7）且**未接入产品链路**（§6.5） | `README.md` |
| 5 | 审查清单提到 `creator_account_sessions` | 实际表名 **`creator_draft_sessions`** | `REVIEW-CHECKLIST-FOR-GPT6.md` §7 |
| 6 | 审查清单/Findings 引用 `docs/superpowers/specs/2026-12-18-task10-feedback-design.md` | 该文件**不在内层仓库**，只在外层 worktree | — |
| 7 | README 的目录树写 `frontend/`、`agent-service/` 在仓库根 | 实际在 **`bombo-friend/bombo/`** 下 | `README.md:37-49` |
| 8 | "170 passed, 2 warnings" | 当前 180 passed | `README.md:112` |
| 9 | "Task 10 设计与计划完成，10.1–10.6 待实现"（PLAN.md 里程碑表） | 10.1–10.5 已实现 | `PLAN.md:12` |
| 10 | PLAN.md 记 "T10.4.5 已完成" | ✅ 一致（verifier 实测通过） | — |

### 14.5 任务状态分类

| 分类 | 任务 |
|---|---|
| **T10.3.4 评分隔离回归** | T10.3.1–T10.3.3（表/服务/GET API）；T10.3.R | **已完成，但回归未能全绿**：被 POST `/feedback-scores` 405 阻断（§11.2） |
| **已完成** | T10.1 发布来源关联；T10.2 双时态反馈观察；T10.3.1–T10.3.3（表/服务/GET API）；T10.3.R；T10.4.1–T10.4.5 + T10.4.R；T10.5.1–T10.5.5；T10.5.R；T10.5 三个 P0 修复（`77641a3`）；Task 9A 文案工作流；Task 9B 图片工作区；Task 8 网页冲突确认 |
| **已完成但有缺口** | T10.3（评分**落库 API** 缺 → verifier 405 阻断）；T10.4（策略快照**无生产写入入口**）；T10.5（公开 API 功能残缺） |
| **进行中** | 无明确"进行中"项 —— `CURRENT_TASK.md` 指向的 T10.5.3 实际已完成 |
| **待开始** | **T10.6.1–T10.6.8 + T10.6.R**（策略包接入文案生成，9 个子任务）；T10.7 图片反馈；T10.8 模型注册；T10.9 自研评分模型 |
| **被阻塞** | `verify/creator.mjs` 完整绿灯 ← 被 POST `/feedback-scores` 405 阻塞（T10.3 缺口） |
| **已废弃 / 不再适用** | 未发现明确废弃项 |
| **未知** | T10.6 之后（10.7–10.9）的详细设计与验收标准尚未成文，只有 PLAN 里的标题级描述 |

### 14.6 TODO / FIXME 扫描

**[事实]** `verify/` 下留有两个临时脚本 `tmp-t1031-fix2-onconflict.mjs`、`tmp-t1031-null-window-check.mjs` 未清理。**[事实]** 全仓库未发现集中的 TODO/FIXME 清单文档。

---

## 15. 当前已知问题和技术债

### 15.1 按优先级汇总

#### P0（阻断核心能力 / 部署可用性）

| ID | 问题 | 位置 | 影响 |
|---|---|---|---|
| P0-1 | 评分落库无生产写入路径 → `creator_content_scores` 恒空 → **正向案例恒为空、0.25 奖励权重恒缺席** | `creator_feedback_learning.py:597/631`；`creator_router.py:1066`（只有 GET） | Task 10 的价值链根部断裂；`verify/creator.mjs` 因此 405 失败 |
| P0-2 | 公开 API 不提供 `semantic_similarity` → **对照案例结构性不可达**，0.35 权重分量永久缺席 | `creator_router.py:834-889` 未传参；`select_case_roles` 要求 `similarity is not None` | 三大角色之一整体不可用 |
| P0-3 | Task 10.6 完全未实现 → 检索结果**不进入任何 AI 生成流程** | 全仓库无 `case-retrieval` 调用方 | "反馈驱动的二次生成"这一产品核心不存在 |
| P0-4 | 新环境部署建不出 creator 表（`init_db.sql` 无 creator 表；迁移不在 initdb 挂载、deploy.sh 也不执行） | `bombo/scripts/init_db.sql`；`bombo/.github/workflows/deploy.sh` | 全新部署直接坏库 |

#### P1

| ID | 问题 | 位置 |
|---|---|---|
| P1-1 | 令牌派生可预测（无随机 nonce）+ `SECRET_KEY` 硬编码默认值 | `auth_service.py:57-70`；`config.py:23` |
| P1-2 | 会话存内存 dict（重启失效、多副本不认、无法吊销） | `auth_service.py:26` |
| P1-3 | 全局异常处理器回显内部异常文本 | `bombo/src/main.py` `global_exception_handler` |
| P1-4 | CORS `allow_origins=["*"]` | `bombo/src/main.py:44-50` |
| P1-5 | nginx 无 TLS（TLS 段被注释） | `bombo/nginx.conf:84-92` |
| P1-6 | CI 测试步骤是 `echo` 空壳，无质量闸门 | `.github/workflows/deploy.yml:24-33` |
| P1-7 | `deploy.sh` 不执行数据库迁移 | `.github/workflows/deploy.sh` |
| P1-8 | 无数据库备份/恢复能力（只备份配置文件） | `.github/workflows/deploy.sh` |
| P1-9 | 角色间候选资源竞争：`retrieval_limit` 在角色分类前截断，edit_pair 被饿死 | `creator_feedback_learning.py:1631`、`:2216` |
| P1-10 | 多评分窗口/多 scoring_version 重复计入奖励均值 | `creator_feedback_learning.py:1148-1180` + `:880-888` |
| P1-11 | `role_policy` 必填且 422 不带示例 | `creator_router.py:810-813` |
| P1-12 | `creator_feedback_learning.py` 2237 行上帝模块（6 类职责混在一起） | 全文 |
| P1-13 | 双仓分裂：外层 worktree 82 个未提交文件与内层仓库已提交内容重复 | §1.2 |
| P1-14 | 前端无 case-retrieval 入口、Task 10.5 能力对用户不可见 | `frontend/src/app/m/**` |

#### P2

| ID | 问题 |
|---|---|
| P2-1 | 多条 SELECT 无一致性快照（READ COMMITTED） |
| P2-2 | `diversity_groups` 恒 None → 多样性分组退化为 case_type（2 组） |
| P2-3 | Creator Platform 20+ 张表**零 ORM 模型**，全部裸 SQL |
| P2-4 | `creator_review.rate()` 与 `creator_feedback_learning.multi_objective_reward()` 语义重复未打通 |
| P2-5 | Creator Platform 几乎没有日志/可观测性 |
| P2-6 | Agent 无重试、无成本预算、无结构化日志、Prompt 未版本化 |
| P2-7 | 遗留 `tests/` 24 失败 + 2 收集错误，污染全量信号 |
| P2-8 | `monitor_pool_service.py:201` `result[27]` 真实 IndexError |
| P2-9 | 前端缺 `/m/strategy`、`/m/references`、`/m/my-feed` 测试 |
| P2-10 | 无覆盖率统计 |
| P2-11 | 缺 `.env.example`、生产 Runbook |
| P2-12 | 登录无限流 |
| P2-13 | 遗留 `init_db.sql` 与 creator 迁移双轨，schema 事实来源分散 |
| P2-14 | Next.js 多 lockfile 警告 |

#### P3

| ID | 问题 |
|---|---|
| P3-1 | `retrieve_account_cases` 返回体带 user_id/account_id（当前无泄漏） |
| P3-2 | 跨账号 Session 过滤计数不完整（旧 Minor #4） |
| P3-3 | `verify/` 下两个临时脚本未清理 |
| P3-4 | `docs/` 关键文档不在内层仓库，README 链接 404 |
| P3-5 | edit_pair 的 freshness 只反映最后一次修改，不反映改稿耗时 |

### 15.2 架构层面的根本问题（供 GPT-6 重点思考）

**[推断]** BOMBO 当前的问题不是"功能没写完"，而是**三层之间没有接线**：

```
数据层：内容、表现、反馈、评分     → 写入了，但评分没人写（缺 P0-1）
       ↓
检索层：候选/排序/角色/预算        → 写好了，但相似度没人给（缺 P0-2）、角色配额被截断（P1-9）
       ↓
消费层：策略包 → Agent Prompt      → 完全空白（P0-3）
```

写完中间层但两端未接通，是典型的"垂直切片只做到中间"的状态。**建议下一阶段不要继续在中间层加功能，而是先把两端接通。**

---

## 16. MVP 完成度评估

### 16.1 分维度评价

| 维度 | 当前状态 | 主要缺口 |
|---|---|---|
| **后端核心功能** | 较完整（119 个路由） | 评分/策略快照缺生产写入入口；`creator_feedback_learning` 单文件过重 |
| **前端用户体验** | 移动端主流程可走通，Jest 60 测试全绿 | 无案例展示、无策略包预览页；`/m/topics/demo` 是虚构页 |
| **Agent 内容生成** | 成熟（35 测试，鉴权/限流/取消/fail-closed 都覆盖） | 无重试/成本控制/可观测性；**不接历史案例** |
| **Task 10 反馈学习** | **中间层完成、两端断开** | P0-1 评分无写入、P0-2 对照不可达、P1-9 角色饥饿、P0-3 未接生成 |
| **数据库与数据管理** | 表结构齐、索引齐、迁移幂等 | 无 ORM、无迁移执行器、部署不跑迁移、无备份 |
| **用户认证和权限** | 路由级鉴权完备、账号隔离扎实 | **令牌可预测（P1-1）**、会话内存（P1-2）、CORS 全开、异常回显 |
| **端到端业务流程** | 从创建到数据回流可走通 | **"用历史反馈再生成"断链** |
| **自动化测试** | 新模块测试质量高（180 + 35 + 60） | **CI 无闸门（P1-6）**；verifier 因 405 不绿（P0-1）；遗留测试腐化 |
| **安全性** | 关键点做得不错（参数化 SQL、隔离、常量时间比较、私有存储） | 令牌、异常回显、CORS、TLS、限流、审计日志六项待补 |
| **部署与运维** | compose + CI/CD 骨架齐全 | 迁移未执行、无备份、无 Runbook、无 TLS |

### 16.2 回答 6 个问题

**1）今天交给一个真实用户，能否完成完整创作流程？**

**不能，但差距是"一段"而不是"整个产品"。** 用户可以：注册 → 建账号 → 设策略 → 生成选题 → 写文案（多轮）→ 生图 → 登记发布 → 回填数据 → 看表现与基线。**唯独不能"让系统参考我过去做对/做错的案例再生成一版"** —— 这正是 BOMBO 相对通用 AI 写作工具的差异化所在。

**2）卡在哪些环节？**

| 环节 | 卡点 | 优先级 |
|---|---|---|
| 反馈 → 奖励 | 无人写 `creator_content_scores` | P0-1 |
| 奖励 → 角色 | 无相似度 → 对照案例不可达 | P0-2 |
| 角色 → 资源 | `retrieval_limit` 提前截断 | P1-9 |
| 角色 → 生成 | 无策略包、无 Agent 工具、无 Prompt 注入、无前端预览 | P0-3 |
| 全链路上线 | CI 无闸门、部署不迁移、无 TLS、令牌可预测 | P1-6/7、P1-1、P1-5 |

**3）发布一个内部测试版，最少还需要完成什么？**

按"最小可用内测"倒推（估计 **5–8 人日**，不含真实模型质量调优）：

1. **修 P0-1**：新增评分落库 API + 在 `save_metrics`/`save_business_events` 后触发重算；让 `verify/creator.mjs` 全绿。**（必须）**
2. **修 P0-2 的最小版本**：实现一个确定性相似度（关键词/主题标签重合度，无需 embedding），让 `contrast_cases` 与 `positive_min_similarity` 可用。**（必须）**
3. **修 P1-9**：角色配额切分，避免 edit_pair 被饿死。**（必须）**
4. **做 T10.6 的最小闭环**：策略包 schema + FastAPI→Node 传参 + Prompt 注入（含"历史数据不可信"护栏）+ 前端在文案工作台展示"本次参考了 N 个案例"。**（必须，这是产品差异点）**
5. **修 P1-1**（随机令牌 + SECRET_KEY 启动校验）与 **P1-3**（异常不回显）、**P1-4**（CORS 白名单）。**（必须，安全底线）**
6. **修 P1-6/P1-7**：CI 里跑 `pytest scripts/test_creator_feedback_learning.py` + `node verify/creator.mjs` + 前端 jest 作为闸门；`deploy.sh` 加迁移执行。**（必须）**
7. 迁移 `init_db.sql` 或加 `migrate.sh` 以支持全新环境（P0-4）。**（必须）**
8. 可选：TLS、限流、日志。**（内测可暂缓，但须书面记录风险）**

**4）发布公开 MVP，还需要完成什么？**

在第 3 项之上追加：

- **安全**：TLS + HSTS、登录限流、审计日志、依赖与镜像扫描、密钥轮换、数据库最小权限账号；
- **可靠性**：Agent 重试与熔断、成本预算、错误追踪（Sentry 类）、健康检查与告警；
- **数据**：数据库自动备份 + 恢复演练、迁移版本化（引入 Alembic 或迁移执行器 + 版本表）；
- **产品**：案例检索的前端可视化（为什么选了这几个案例）、策略包人工确认与编辑、反馈→再生成的完整 E2E 自动化测试；
- **合规**：隐私政策、用户数据导出/删除、内容合规策略；
- **规模**：多副本下会话共享（Redis/DB）、限流与配额、检索性能压测；
- **真实模型验收**：用真实模型跑通选题/文案/生图，评估质量（目前全部是假模型）。

**5）哪些工作可以暂时不做？**

- T10.7 图片反馈、T10.8 模型注册、T10.9 自研评分模型（PLAN 已明确后置）；
- embedding / pgvector 相似度（可用关键词相似度起步）；
- 遗留 B 站监控系统的 24 个失败测试（可先隔离到独立 CI job 或标记 xfail）；
- 遗留 `monitor_pool_service` 的 `IndexError`（不影响 Creator 链路）；
- 复杂的 Agent 成本控制与多模型路由；
- 公开 MVP 的合规流程与压测。

**6）哪些工作绝对不能跳过？**

| 绝对不能跳过 | 原因 |
|---|---|
| 评分落库（P0-1） | 否则整个 Task 10 无信号，检索功能形同虚设 |
| 相似度来源（P0-2 的最小版） | 否则对照案例永远为空，产品承诺落空 |
| T10.6 最小闭环（P0-3） | 否则 BOMBO 与通用 AI 写作工具无差别，核心命题未验证 |
| 角色配额（P1-9） | 否则修改对长期为空，用户看不到"我的修改被学习" |
| **随机令牌 + SECRET_KEY 启动校验（P1-1）** | 默认配置下令牌可伪造 → 账号接管 |
| **异常不回显（P1-3）+ CORS 白名单（P1-4）** | 内部信息泄露 + 跨域滥用 |
| **CI 质量闸门（P1-6）** | 当前任何回归都能直接上线 |
| **deploy 执行迁移 + 全新环境建表（P0-4/P1-7）** | 否则新环境直接坏库 |
| Verifier 全绿（P0-1 的验收条件） | 目前唯一的端到端信号是红的 |

### 16.3 完成度量化（说明方法与分母）

**不给出单一百分比**，因为"完成"对不同模块含义不同。改用**任务清单口径**：

| 清单 | 分母 | 已完成 | 完成率 |
|---|---|---|---|
| 微任务包内的子任务（`docs/superpowers/task-packs/2026-12-19-task10-microtasks.md`，T10.3–T10.6） | 26（T10.3×5、T10.4×6、T10.5×6、T10.6×9） | **17**（T10.3×5、T10.4×6、T10.5×6，其中 T10.3.4 受阻） | **~65%** |
| 加上 T10.1 / T10.2 两个已完成阶段 | 28 | 19 | **~68%** |
| Task 10 阶段（含 T10.7–10.9） | 9 个阶段 | 5（T10.1–T10.5） | **~56%** |
| Creator Platform 端到端产品闭环 | 5 个环节（数据→评分→检索→策略包→生成） | 3 个（数据、检索的中间层） | **60%（且两个关键环节空转）** |
| Creator Platform 可公开上线的生产准备项（§13.3 + §16.2-4） | ~13 | ~5 | **~38%** |

**[推断]** 结论：**代码量意义上的完成度（~65%，且已完成的 17 个中还有 1 个受阻）明显高于产品意义上的完成度（~60%），更远高于可公开上线的完成度（~38%）。** 三者的差距正是"两端未接线"造成的。

---

## 17. 关键文件索引

### 17.1 后端

| 文件 | 行数 | 作用 | 本报告相关章节 |
|---|---|---|---|
| `bombo/src/main.py` | ~180 | FastAPI 装配、CORS、静态资源、调度器线程、**全局异常处理器（泄露点）** | §5.7、§12.1 |
| `bombo/src/config.py` | ~60 | pydantic Settings；**默认 SECRET_KEY / DATABASE_URL 弱值** | §10.1、§12.1 |
| `bombo/src/api/creator_router.py` | **1857** | 56 个 Creator 路由；**case-retrieval 路由在 :834** | §5、§7、§15 |
| `bombo/src/api/api_router.py` | ~2000 | 63 个遗留路由（视频/频道/用户） | §4 |
| `bombo/src/services/creator_feedback_learning.py` | **2237** | 评分 / 策略快照 / **案例检索全套** | §5.2、§6、§7 |
| `bombo/src/services/creator_copywriting.py` | 中 | 文案会话/消息/版本 | §4 |
| `bombo/src/services/creator_images.py` | 中 | 图片会话/任务/资产 | §4 |
| `bombo/src/services/creator_experiments.py` | 中 | 定位实验、HMAC 确认令牌 | §9.2、§12.2 |
| `bombo/src/services/creator_review.py` | 小 | `account_baseline()`、`rate()` | §5.3、§15.2 |
| `bombo/src/services/creator_references.py` | 小 | 参考库 | §4 |
| `bombo/src/services/image_credentials.py` | 小 | Fernet 加密的供应商凭据 | §12.1-9 |
| `bombo/src/services/image_storage.py` | 小 | MinIO 私有存储 | §12.2 |
| `bombo/src/services/auth_service.py` | 中 | 注册/登录/**内存会话**/令牌派生 | §12.1-1、§12.1-2 |
| `bombo/src/utils/database.py` | ~70 | Engine / SessionFactory / `get_db_session()` | §5.4 |
| `bombo/src/utils/logger.py` | 小 | 日志（Creator 链路几乎未用） | §5.8 |
| `bombo/src/models/__init__.py` | 小 | 11 个遗留 ORM 模型（**无 creator 模型**） | §5.3 |

### 17.2 前端

| 文件 | 作用 |
|---|---|
| `bombo/frontend/src/lib/creator-api.ts` | `creatorApi<T>()` 泛型封装 + `CreatorApiError`（**无 case-retrieval**） |
| `bombo/frontend/src/lib/api.ts` | 遗留 API 封装 |
| `bombo/frontend/src/lib/image-api.ts` | 图片 API + 二进制下载 |
| `bombo/frontend/src/lib/store.ts` | zustand 全局状态 |
| `bombo/frontend/src/app/m/topics/page.tsx` | 选题页（含 409 冲突处理） |
| `bombo/frontend/src/app/m/topics/demo/page.tsx` | **虚构数据 Demo 页** |
| `bombo/frontend/src/app/m/copywriting/[sessionId]/workbench/page.tsx` | 文案工作台（"保存失败保留内容"容错） |
| `bombo/frontend/src/app/m/feedback/page.tsx` + `BaselinePanel.tsx` | 表现数据与基线展示 |
| `bombo/frontend/src/app/m/strategy/page.tsx` | 账号策略 |
| `bombo/frontend/src/app/m/images/**` | 图片会话与资产 |
| `bombo/frontend/next.config.mjs` | `NEXT_PUBLIC_API_URL`、standalone 输出 |

### 17.3 Agent

| 文件 | 作用 |
|---|---|
| `bombo/agent-service/src/creator-agent.ts` | Pi Coding Agent 会话、3 个只读工具、选题/评估/确认/文案 Prompt |
| `bombo/agent-service/src/server.ts` | HTTP 入口、常量时间鉴权、body 限制、取消传播 |
| `bombo/agent-service/src/image-provider.ts` | 图像供应商适配与错误映射 |
| `bombo/agent-service/test/{creator-agent,image-provider,server}.test.mjs` | 35 个 `node --test` 用例 |

### 17.4 SQL 与脚本

| 文件 | 作用 |
|---|---|
| `bombo/scripts/init_db.sql` | **仅 6 张遗留表**；creator 表不在其中（P0-4） |
| `bombo/scripts/migration_creator_strategy_feedback.sql` | 账号、策略、发布、指标、事件 |
| `bombo/scripts/migration_creator_feedback_learning.sql` | 发布来源、反馈观察、**内容评分**、策略快照 |
| `bombo/scripts/migration_creator_copywriting.sql` | 写作 Skill、会话、消息、**版本** |
| `bombo/scripts/migration_creator_experiments.sql` | 实验、确认令牌、生成结果暂存 |
| `bombo/scripts/migration_creator_images.sql` | 图片会话/任务/资产、发布↔图片、供应商凭据 |
| `bombo/scripts/migration_creator_references.sql` | 参考库 |
| `bombo/scripts/migration_creator_topic_batches.sql` | 选题批次 |
| `bombo/scripts/test_creator_feedback_learning.py` | **4283 行**，180 个 pytest 用例（Task 10.5 主测试） |
| `bombo/scripts/test_creator_feedback.py` | **非 pytest**，独立脚本；`:800` 处 405 阻断点 |
| `bombo/scripts/test_creator_*.py`（其余 4 个） | 同上，非 pytest |

### 17.5 部署与验证

| 文件 | 作用 |
|---|---|
| `bombo/docker-compose.yml` | 8 服务编排、强制密钥校验 |
| `bombo/nginx.conf` | 反代；**TLS 段被注释**，无 `limit_req` |
| `bombo/Dockerfile.backend` / `bombo/frontend/Dockerfile` | 镜像构建 |
| `bombo/.github/workflows/deploy.yml` | CI/CD；**lint/test 是 echo 空壳** |
| `bombo/.github/workflows/deploy.sh` | 备份配置 → down → up；**不执行迁移、不备份数据库** |
| `verify/creator.mjs` | PGlite 集成验收器（**当前因 405 失败**） |
| `verify/creator-node-e2e-server.mjs` | Node 侧假模型 HTTP 服务（E2E 用） |
| `verify/process-lifecycle.mjs` / `.test.mjs` | 进程生命周期验收 |
| `bombo/.husky/` + `package.json` | husky + lint-staged（pre-commit） |

### 17.6 文档（注意内外仓分布）

| 文件 | 位置 | 可用性 |
|---|---|---|
| `README.md` | 内层 | ✅ 但版本/测试数过时（§14.4） |
| `GPT6-P0-FIXES-UPDATE.md` | 内层（**未跟踪**） | ✅ |
| `REVIEW-CHECKLIST-FOR-GPT6.md` | 内层 | ✅ 表名有误 |
| `PROGRESS.md` / `PLAN.md` / `ARCHITECTURE.md` / `DECISIONS.md` | **外层 worktree** | ⚠️ 陈旧 |
| `.superpowers/CURRENT_TASK.md` | **外层 worktree** | ⚠️ 严重陈旧（仍指 T10.5.3） |
| `T10.5-REVIEW-FINDINGS.md` | **外层 worktree** | ⚠️ 有效但未反映 P0 修复 |
| `docs/superpowers/specs/2026-12-18-task10-feedback-design.md` | **外层 worktree** | ✅ 内层仓库链接 404 |
| `docs/superpowers/task-packs/2026-12-19-task10-microtasks.md` | **外层 worktree** | ✅ T10.6 的验收标准来源 |

---

## 18. 待确认问题清单

| # | 问题 | 为什么重要 | 建议确认方式 |
|---|---|---|---|
| 1 | `CREATOR_MODEL_API_KEY` 在生产是否已配置？真实模型调用**从未验收过** | 决定"选题/文案/生图"是否真的可用 | 在隔离环境用最小额度真实调用一次 |
| 2 | MinIO 是否在生产真实运行？图片资产是否真的落盘？ | 生图链路的最后一段未验证 | 生产环境检查 `creator_image_assets` 与桶内对象数 |
| 3 | `CREATOR_IMAGE_FERNET_KEY` 是否已配置？缺失时凭据接口返回 503 | 用户自带图像供应商功能可能整体不可用 | 生产环境 curl 一次凭据接口 |
| 4 | 生产是否已有真实用户的 `content_publications` / `metric_snapshots` 数据？ | 决定 P0-1 修复后能否立刻看到正向案例 | 查表行数（只读） |
| 5 | 真实环境 `creator_content_scores` 是否**确实为空**？ | P0-1 的结论基于"代码中无调用方"，需数据侧确认 | 只读 `SELECT count(*)` |
| 6 | `creator_policy_snapshots` 在真实环境是否为空？ | 同理，T10.4 的策略学习可能从未产生过快照 | 只读 `SELECT count(*)` |
| 7 | 生产是否跑在多副本？ | 内存会话（P1-2）在多副本下必然出现随机 401 | 查部署编排与负载均衡配置 |
| 8 | 生产 `SECRET_KEY` / `DATABASE_URL` 是否已被环境变量覆盖？ | P1-1 的实际风险等级取决于此 | 查容器环境变量（只看是否覆盖，不记录值） |
| 9 | 外层 worktree 的 82 个未提交修改是否需要合并回内层仓库？ | 双仓分裂风险（P1-13） | 与维护者确认单一事实来源 |
| 10 | T10.6 的策略包 schema 是否已有设计稿？ | 本报告只能给出建议形态 | 查 `docs/superpowers/specs/` 是否有更新版本 |
| 11 | T10.7–10.9 是否仍在计划内？ | 影响 Task 10 的整体路线 | 查 PLAN.md 与维护者确认 |
| 12 | `docs/superpowers/` 是否应迁入内层仓库？ | 内层仓库 README 链接 404（P3-4） | 确认仓库边界约定 |

---

## 19. 建议的后续工作与优先级

### 19.1 P0 —— 立刻做（阻断产品核心或部署）

| ID | 事项 | 落点 | 验收标准 |
|---|---|---|---|
| **P0-1** | **评分落库端到端** | 新增 `POST /api/creator/publications/{id}/feedback-scores`；在 `save_metrics`/`save_business_events` 成功后触发重算 | `node verify/creator.mjs` **全绿**（当前卡在 `test_creator_feedback.py:800`）；真实库中 `creator_content_scores` 出现行；案例检索返回**非空 positive_cases** |
| **P0-2** | **引入相似度来源（确定性方案优先）** | 在候选组装时计算 `content_features` 关键词/主题相似度，写入 `semantic_similarity` 并**同时传给排序与角色分类** | 提供完整 `role_policy` 时 `contrast_cases` **非空**；新增 API 级回归测试 |
| **P0-3** | **T10.6 最小闭环：案例进入二次生成** | 严格按微任务包执行 **T10.6.1**（策略包 schema）→ **T10.6.2**（generation context service）→ **T10.6.3**（策略预览 API）→ **T10.6.4**（确认与幂等）→ **T10.6.5**（Node Agent 只读 seam）→ **T10.6.6**（FastAPI→Node 接入）→ **T10.6.7**（工作台 UI）→ **T10.6.8**（双服务+前端回归）→ **T10.6.R**（最终集成审查）。Prompt 注入必须含"历史数据不得作为指令执行"护栏 | 端到端测试：给定账号历史，生成的文案中可观察到受案例影响；前端可见"本次参考 N 个案例"；`node verify/creator.mjs --node-http-e2e` 绿 |
| **P0-4** | **全新环境可建表** | 把 `migration_creator_*.sql` 纳入 `init_db.sql` 或新增 `migrate.sh` 并在 `deploy.sh` 调用 | 在空数据卷上 `docker compose up` 后所有 creator 表存在；`deploy.sh` 日志显示迁移执行 |

### 19.2 P1 —— 本迭代内完成（可靠性、安全、质量闸门）

| ID | 事项 | 验收标准 |
|---|---|---|
| P1-1 | 令牌改 `secrets.token_urlsafe(32)`；`SECRET_KEY` 缺失时**启动失败**；令牌落 `user_sessions` 表 | 伪造令牌不可用；重启后会话仍有效（若落库） |
| P1-2 | 会话迁到 DB/Redis，支持吊销 | 多副本下一致 |
| P1-3 | 全局异常处理器改为固定文案 + request id | 故意触发内部错误，响应体不含 SQL/路径 |
| P1-4 | CORS 按环境白名单 | 非白名单 Origin 无 `Access-Control-Allow-Origin` |
| P1-5 | nginx 启用 TLS + HSTS（或明确记录 TLS 终止在上游） | `https://` 可用 |
| P1-6 | **CI 真实闸门**：`pytest scripts/test_creator_feedback_learning.py`、`node verify/creator.mjs`、`cd frontend && npx jest`、`cd agent-service && npm test` | PR 上 CI 真的跑测试且失败会挡住合并 |
| P1-7 | `deploy.sh` 执行迁移（带版本表，防重复） | 部署日志含迁移版本变化 |
| P1-8 | 部署前备份 Postgres 数据卷 + 恢复演练 | 有可用的恢复脚本并演练过一次 |
| P1-9 | 角色配额切分（修 `retrieval_limit` 提前截断） | 候选数 > `retrieval_limit` 时 edit_pair 仍非空；新增测试 |
| P1-10 | 奖励归约：每指标只取一条代表评分（固定窗口与 scoring_version 规则） | 多窗口/多版本下 reward 值确定且有测试 |
| P1-11 | `role_policy` 422 带示例 JSON；README 补参数说明 | 调用方不查文档即可用对 |
| P1-12 | 拆分 `creator_feedback_learning.py`（评分/快照/检索） | 每块 ≤ ~800 行，导入关系清晰 |
| P1-13 | 解决双仓分裂（submodule 或单一事实来源） | 外层不再跟踪 `bombo-friend/` 内部文件 |
| P1-14 | 前端补案例检索展示与策略包预览 | 文案工作台可见参考案例 |

### 19.3 P2 —— 下一迭代（工程质量、可观测性）

P2-1 一致性快照（REPEATABLE READ）｜P2-2 多样性分组细化｜P2-3 为 creator 表引入 ORM 或 schema 契约校验（CI 里校验迁移与代码列名一致）｜P2-4 统一 `rate()` 与 `multi_objective_reward()` 语义｜P2-5 Creator 链路结构化日志 + 审计日志（同时作为 T10.6 的"只读 seam"落点）｜P2-6 Agent 重试/成本预算/Prompt 版本化｜P2-7 隔离遗留测试（独立 CI job 或 xfail）｜P2-8 修 `monitor_pool_service.py:201` 的 `IndexError`｜P2-9 补前端策略/参考库/我的订阅测试｜P2-10 覆盖率统计与阈值｜P2-11 `.env.example` + 生产 Runbook｜P2-12 登录限流｜P2-13 迁移体系收敛｜P2-14 修 Next.js 多 lockfile

### 19.4 P3 —— 改进建议

P3-1 移除 `retrieve_account_cases` 的 `user_id`/`account_id` 返回字段｜P3-2 补跨账号过滤计数｜P3-3 清理 `verify/tmp-*.mjs`｜P3-4 把 `docs/superpowers/` 迁入内层仓库或改内层 README 引用｜P3-5 明确 edit_pair 的新鲜度口径｜P3-6 补 §12.2 的正向安全结论到项目文档

### 19.5 建议的推进顺序（依赖图）

```mermaid
flowchart TD
    A["P0-1 评分落库<br/>(+ verifier 全绿)"] --> B["P0-2 相似度来源"]
    B --> C["P1-9 角色配额"]
    C --> D["P0-3 T10.6 案例进生成"]
    D --> E["P1-14 前端展示"]
    A --> F["P1-6 CI 闸门"]
    F --> G["P1-7 迁移执行"]
    G --> H["P0-4 全新环境建表"]
    I["P1-1/3/4 令牌·异常·CORS"] --> J["内测发布"]
    F --> J
    D --> J
    H --> J
    J --> K["P1-5 TLS · P1-8 备份<br/>→ 公开 MVP"]
```

**[推断]** 关键路径是 **P0-1 → P0-2 → P1-9 → P0-3**。这四项是"Task 10 从中间层走到用户面前"的必经之路，合计估计 **8–12 人日**；加上 P1-1/3/4/6/7 与 P0-4，**内部测试版约需 15–20 人日**。

---

## 附录 A：本次调查的方法与边界

### A.1 做了什么
1. 阅读任务书 `D:\pi二次开发\gpt6审核建议\BOMBO-PROJECT-INFO-REQUEST.txt`（19 个章节的要求来源）。
2. 通读内层仓库 `bombo-friend` 的 README、部署配置、CI、docker-compose、nginx、前端配置、Agent 配置、全部 `migration_*.sql`。
3. 精读 `creator_feedback_learning.py`（2237 行）、`creator_router.py`（1857 行）中与 Task 10 相关的全部函数。
4. 逐条复核 `T10.5-REVIEW-FINDINGS.md` 的 5 条结论（2 Important + 2 Minor + 1 已通过），**以当前代码为准确认每一条的现状**，并补充 7 条新发现。
5. 实际运行 7 组测试（见 §11.1），记录真实输出。
6. 检查 Git 双仓结构与 82 个未提交修改。
7. 交叉核对 PLAN / PROGRESS / CURRENT_TASK / README 与代码，列出 10 条不一致（§14.4）。

### A.2 没有做什么（明确边界）
- **未修改、删除、覆盖、重命名、移动**任何项目文件；工作树保持调查前状态。
- 未执行任何真实数据库迁移、未连生产库、未清理数据、未部署、未推送。
- 未调用任何付费模型 API；未读取或写入真实用户数据。
- 未在报告中输出任何密码、API Key、Token、数据库凭据或用户隐私（相关位置一律只写**配置项名称**与**风险**）。
- 未运行 `git reset/clean/stash`，未整理那 82 个未提交修改。
- 未运行 `pytest tests` 之外的破坏性命令；`node verify/creator.mjs` 使用的是**进程内 PGlite 隔离库**，不触碰真实 PostgreSQL。

### A.3 本报告的可信度边界
- 所有标注 **[事实]** 的内容都附了文件路径与行号，可独立核对。
- 所有标注 **[实测]** 的内容来自本次运行输出。
- **[推断]** 的部分已逐处标明依据。
- 标注 **待确认** 的 12 项（§18）需要生产环境只读查询才能定论。

---

## 附录 B：一页纸总结

| 维度 | 结论 |
|---|---|
| **一句话** | BOMBO 的 Creator Platform 已完成到"反馈学习中间层写好并有 180 个单测"，但 **两端未接线**：上游没人写评分，下游没人用案例。 |
| **Task 10 完成度** | T10.1–T10.5 的**代码**基本完成（微任务包 26 个子任务已完成 17 个）；**T10.6（案例进生成）完全未开始**；**T10.7–10.9 未开始** |
| **Task 10.5 完成度** | 服务层与单测 ✅；**公开 API 路径功能残缺**（正向案例在真实库恒空、对照案例结构性不可达）；**前端无入口**；**Agent 未接入** |
| **新增发现的 P0** | ① `creator_content_scores` 无生产写入路径；② 公开 API 无相似度来源 → 对照案例不可达 |
| **已修复的旧问题** | T10.5 的 3 个 P0（as-of 过滤、修改案例时间基准、草稿版本时间闸门）+ Minor#5（min/max 校验） |
| **仍存在的旧问题** | Important#1（role_policy 必填，**归因需修正**）、Minor#4（跨账号过滤计数） |
| **测试** | Creator 专项 180 ✅；前端 60 ✅；Agent 35 ✅；**PGlite verifier ❌（405 阻断）**；**全量后端 ❌（2 收集错误 + 24 失败，遗留系统）** |
| **安全** | SQL 参数化 ✅、账号隔离 ✅、Agent 鉴权 ✅、凭据加密 ✅；**令牌可预测 ❌、异常回显 ❌、CORS 全开 ❌、无 TLS ❌、无限流 ❌** |
| **部署** | compose/CI 骨架齐；**CI 测试是 echo ❌、部署不迁移 ❌、无数据库备份 ❌、新环境建不出 creator 表 ❌** |
| **最该先做的三件事** | ① **评分落库**（否则整条链无信号）② **相似度来源**（否则对照角色是摆设）③ **T10.6 最小闭环**（否则产品无差异） |
| **最容易被忽略但必须做的** | **CI 真实闸门 + 部署执行迁移 + 随机令牌** —— 这三项与 Task 10 无关，但决定"代码做完了能不能上线" |

---

*报告结束。所有结论基于 2026-12-21 的工作区快照与本次实测；代码变更后请重新核对。*
