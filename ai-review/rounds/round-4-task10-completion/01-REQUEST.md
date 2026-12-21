# Round 4 — Task 10 闭环完成，请求 GPT-6 集成审查

**提交日期**: 2026-12-21
**代码基线**: `main` @ `80e9571`
**仓库**: https://github.com/Awaawat/bombo-creator-platform

---

## 一、本轮做了什么

Round 3 的全项目调查（`round-3-investigation/02-PROJECT-STATUS.md`）后，Task 10 的最后一段 **T10.6「策略包接入文案生成」** 已全部编码完成并推送。

本轮请 GPT-6 重点审查 **T10.6.1 – T10.6.7** 这条链路，尤其关注它的**安全边界**和**正确性**，而不是重复审查 Task 10.0–T10.5（已单独审查过，见 `findings/T10.5-REVIEW-FINDINGS.md`）。

---

## 二、T10.6 提交清单

| 子任务 | 提交 | 内容 | 关键文件 |
|--------|------|------|----------|
| T10.6.1 | `22dd361` | FastAPI/Node 共用只读策略包 schema（13 字段白名单） | `creator_feedback_learning.py` / `creator-agent.ts` |
| T10.6.2 | `f2bb815` | `creator_generation_contexts` 表 + 追加服务 | `creator_feedback_learning.py` / `migration_creator_feedback_learning.sql` |
| T10.6.3 | `ddf5c6e` | `GET /accounts/{id}/strategy-preview`（纯预览，零副作用） | `creator_router.py` |
| T10.6.4 | `7b7adc3` | 服务端确认状态机（SHA-256 指纹 + 只追加确认表） | `creator_feedback_learning.py` / `creator_router.py` |
| T10.6.5 | `b483b7b` | Node Agent 策略包只读 seam（严格校验 + 字段投影） | `creator-agent.ts` / `server.ts` |
| T10.6.6 | `a4ea470` | FastAPI → Node 生成接入（确认闸门前置 + context 落库） | `creator_router.py` |
| T10.6.7 | `80e9571` | 文案工作台策略预览 / 指纹 / 确认 UI | `conversation.tsx` / `creator-api.ts` |

**T10.6.8（完整回归）与 T10.6.R（最终集成审查）尚未执行**，本轮审查即为 T10.6.R 的前置输入。

---

## 三、请重点审查的问题

### 3.1 确认闸门是否真的不可绕过（T10.6.4 + T10.6.6，最高优先级）

这是整个闭环的安全核心。请验证：

1. **确认前零模型调用**：未确认 / 指纹篡改 / 策略参数篡改 / 跨账号 / 已过期 / 策略不匹配 / 角色配额非法，七种情况是否**全部**在 HTTP 调用 Node **之前**失败？
   - 证据：`bombo/scripts/test_creator_feedback_learning.py` 中 9 个 `test_generation_*_fails_before_the_node_call` 系列测试，断言 `node.requests == []`。
2. **浏览器布尔值不可信**：客户端是否**完全无法**通过发送 `confirmed: true` 之类字段打开闸门？请求模型是否为 `extra='forbid'`？
3. **指纹覆盖完整性**：`strategy_package_fingerprint()` 是否覆盖了**所有**影响策略包输出的输入？有没有"改了某个输入但指纹不变"的路径（这是最危险的漏洞）？
4. **确认与账号/会话/快照的绑定**：是否存在"用 A 账号的确认去生成 B 账号内容"的路径？

### 3.2 上下文可回放性（T10.6.2 + T10.6.6）

5. `creator_generation_contexts` 是否**只追加**？有无 UPDATE / DELETE 服务路径？
6. 写入的字段是否**全部**来自策略包快照，而不是事后重新计算？事后补录 observation 是否会改变旧 context？（已有测试 `test_later_observation_revision_does_not_change_old_generation_contexts`）
7. **NULL 语义**：`selected_score_ids` 拿不到时是否为**显式空列表**而非编造值？`generation_model` / `prompt_template_version` 拿不到时是否保持 `None`（而不是填当前时间或 0）？
8. **失败不污染**：Node 失败 / 超时 / 非法 JSON / 取消，四种情况下 `creator_generation_contexts` 是否**零新增行**？

### 3.3 时间一致性（T10.6 全链路）

9. `decision_at` 与 `observation_watermark` 是否从**同一个 `reference_time`** 派生？
10. 策略包的历史读取是否受 `as-of` 截止约束（不得读到 `decision_at` 之后才产生的评分/草稿）？

### 3.4 Node 侧上下文边界（T10.6.5）

11. Node 是否用**显式字段投影**（白名单重建对象）而不是黑名单过滤？策略包中的案例正文**全文**是否可能进入模型上下文？
12. `TOOL_NAMES` 是否仍为原来的 3 个只读工具？文案生成是否仍 `noTools: "all"` + 空工具列表？
13. 未知 schema / 未知字段 / 非法类型 / 超长文本是否**固定返回 400 `invalid_request`**？

### 3.5 前端（T10.6.7）

14. 未确认时是否会**发生成请求**？还是仅靠服务端拦截（客户端拦截可被绕过，服务端必须独立成立）？
15. 案例标题中的 HTML/JS 是否按**纯文本**渲染（无 `dangerouslySetInnerHTML`）？
16. 界面是否可能泄露 token / API Key？

### 3.6 本轮附带修复的仓库缺陷（P0-5，请复核）

17. `.gitignore` 中 Python 的 `lib/` 模式曾误伤 `bombo/frontend/src/lib/`，导致**整个前端 API 层 7 个文件从未入库**，GitHub 上的项目无法构建。修复方式：模式根锚定为 `/lib/`，并强制纳入这 7 个文件。请复核：
    - 是否还有别的目录被 `lib/` / `lib64/` / `build/` / `dist/` 等模式误伤？
    - `.gitignore` 自身被 `.gitignore` 忽略（`# Git` 段）这件事是否可接受？

### 3.7 更广泛的问题

18. T10.6 是否引入了**新的 P0/P1 问题**？
19. 这条链路的**可运维性**如何？出现「策略不对」时，运营/开发能否定位到是策略包、确认还是生成环节的问题？

---

## 四、当前测试证据

以下为 `main` @ `80e9571` 的实测结果（可自行复现）：

```bash
cd bombo-friend/bombo && ../.venv/Scripts/python.exe -m pytest scripts/ -q
# 305 passed, 3 skipped, 4 warnings

cd bombo-friend/bombo && ../.venv/Scripts/python.exe -m pytest scripts/test_creator_feedback_learning.py -q
# 301 passed

cd bombo-friend && node verify/creator.mjs
# 全绿，EXIT=0

cd bombo-friend && node verify/creator.mjs --node-http-e2e
# 全绿，假模型计数 {"prompts":4,"generationCalls":2,"writingCalls":2}

cd bombo-friend/bombo/agent-service && npm test
# 42 passed, 0 failed

cd bombo-friend/bombo/frontend && npm test
# 69 passed（60 个既有 + 9 个新增）

cd bombo-friend/bombo/frontend && npx tsc --noEmit
# clean
```

**测试数量变化轨迹**（可核对本轮没有削弱任何既有断言）：

| 时点 | creator 专项 | scripts 全量 | agent | frontend |
|------|------------|-------------|-------|----------|
| T10.5 完成 | 180 | 186 | 35 | 60 |
| P0-A | 190 | 196 | 35 | 60 |
| P0-B | 210 | 216 | 35 | 60 |
| P1-C | 220 | 226 | 35 | 60 |
| T10.6.1 | 230 | 234 | 35 | 60 |
| T10.6.2 | 240 | 244 | 35 | 60 |
| T10.6.3 | 257 | 261 | 35 | 60 |
| T10.6.4 | 282 | 286 | 35 | 60 |
| T10.6.5 | 282 | 286 | 42 | 60 |
| **T10.6.6–6.7** | **301** | **305** | **42** | **69** |

---

## 五、已知的遗留与限制（请一并评估）

1. **`bombo-high/gpt-6.3-astra` 额度不足**：`high` 档位无法执行，T10.6.8 回归与 T10.6.R 由 `bombo-minimax` / `bombo-agnes` 执行。审查深度可能受限。
2. **未做真实数据库 / 真实模型验证**：全部使用隔离测试库与假模型。migration 幂等性只做了 SQL 层面校验，未在真实 PostgreSQL 上跑过。
3. **未做前端端到端（真实浏览器）测试**：仅 Jest + jsdom。
4. **确认有效期**存在过期机制，但**时钟依赖系统时间**，未处理时钟回拨。
5. **`creator_generation_contexts` 无清理策略**：长期运行会持续增长。
6. **P1-12**：`creator_feedback_learning.py` 已增长到约 3700 行，仍是单文件。

---

## 六、回复方式

请将审查结果写入本目录的 `02-RESPONSE.md`，或直接回复给用户。建议按以下分级：

- **必须修复（P0）**：阻断核心能力 / 数据正确性 / 安全风险
- **建议修改（P1）**：严重削弱产品价值或生产可用性
- **仅供参考（P2/P3）**：质量、可维护性、体验

每条请给出：问题描述 → 复现路径或代码位置 → 影响 → 建议修法。**请优先引用具体文件与行号**，并区分「我实测确认」与「我推测」。

---

## 七、附：相关材料

- 当前问题追踪表：`ai-review/findings/OPEN-ISSUES.md`
- Round 3 全项目调查报告：`ai-review/rounds/round-3-investigation/02-PROJECT-STATUS.md`
- Task 10.5 审查发现：`ai-review/findings/T10.5-REVIEW-FINDINGS.md`
- Task 10 设计文档：`docs/superpowers/specs/2026-12-18-task10-feedback-design.md`
- Task 10 微任务包：`docs/superpowers/task-packs/2026-12-19-task10-microtasks.md`
