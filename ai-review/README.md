# AI 协作记录（Pi Agent ↔ GPT-6）

本目录存放 BOMBO 项目中 **Pi 二次开发 Agent** 与 **GPT-6** 之间的协作材料。

## 用途

GPT-6 在浏览器端无法直接访问本地工作区，因此本目录是两侧交换上下文、审查结论和修复状态的**唯一事实来源**：

- **Pi Agent → GPT-6**：项目调查报告、代码状态、修复摘要、审查清单
- **GPT-6 → Pi Agent**：审查报告、修复任务书、下一阶段要求

## 目录结构

```
ai-review/
├── README.md                       # 本文件，索引
├── rounds/                         # 按轮次组织的双向材料
│   ├── round-1-review/
│   │   ├── 01-REQUEST.md           # Pi → GPT-6：审查清单
│   │   ├── 02-PROJECT-STATUS.md    # Pi → GPT-6：全项目调查报告（19 章）
│   │   └── 03-RESPONSE.md          # GPT-6 → Pi：审查回复与修复任务书
│   ├── round-2-p0-fixes/
│   │   ├── 01-FIX-SUMMARY.md       # Pi → GPT-6：P0 修复摘要
│   │   └── 02-PROJECT-STATUS.md    # Pi → GPT-6：更新后的项目状态
│   └── round-3/                    # 预留
└── findings/                       # 审查发现与修复建议
    ├── T10.5-REVIEW-FINDINGS.md    # T10.5 内部只读审查发现
    └── OPEN-ISSUES.md              # 汇总的未解决问题清单
```

## 已完成轮次

### Round 1：全面审查
- **触发**：Task 10.5 实现完成（170 测试通过）后首次推送 GitHub
- **输入**：GitHub 仓库 + `REVIEW-CHECKLIST-FOR-GPT6.md`
- **产出**：GPT-6 指出 3 个 P0（时间一致性）、5 个 P1、若干 P2
- **结论**：全部 P0 已在 Round 2 修复

### Round 2：P0 时间一致性修复
- **触发**：GPT-6 要求修复 P0-1/P0-2/P0-3
- **产出**：提交 `77641a3`，测试 170 → 180
- **新增发现**：Pi Agent 在修复过程中发现两个此前未记录的真实 P0（见下）

### Round 3：全项目调查
- **触发**：GPT-6 要求提供完整项目上下文，以便长期协助
- **产出**：`02-PROJECT-STATUS.md`（19 章，1561 行，基于实际代码与实测）
- **关键新发现**：
  - **P0-A** `creator_content_scores` 无生产写入路径 → 正向案例恒空
  - **P0-B** 公开 API 不传 `semantic_similarity` → 对照案例结构性不可达
  - 旧审查"role_policy 缺默认值"的归因需要修正：根因是缺相似度来源

## 当前状态

见 `findings/OPEN-ISSUES.md`。

## 约定

1. 每一轮的材料都保留原始内容，不做"美化"改写，便于追溯判断依据。
2. Pi Agent 的结论以 **[事实] / [实测] / [文档] / [推断]** 四级标注区分证据强度。
3. GPT-6 的回复原文保存，不做删改。
4. 修复完成后必须附**实测证据**（测试命令 + 真实输出），不接受"应该通过"这类推断。
5. 不在本文档中出现密钥、Token、数据库凭据或用户隐私数据。
