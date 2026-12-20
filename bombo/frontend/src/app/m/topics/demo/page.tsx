"use client";

import { useState } from "react";

type Scenario = "aligned" | "adjustable" | "serious" | "refuse";
type Topic = { title: string; audience: string; angle: string; reason: string; variable: string; hypothesis: string; risk: string };
type DemoResult = { assessment: string; topics: Topic[]; highRisk: boolean };

const scenarios: Record<Scenario, { label: string; idea: string; classification: string; reason: string; preserved: string; adjustment: string; risk: string }> = {
  aligned: { label: "1 · 与账号定位一致", idea: "帮上班族做一套 10 分钟、无需器械的午休拉伸和轻运动计划。", classification: "none", reason: "想法延续低门槛、易执行的健身内容。", preserved: "帮助上班族利用碎片时间活动身体", adjustment: "无须调整", risk: "演示动作时仍需提示适用人群和安全边界。" },
  adjustable: { label: "2 · 保留意图，只调整表达", idea: "写一篇《练一次就治好腰痛》的居家动作推荐，帮助久坐上班族活动身体。", classification: "adjustable", reason: "治疗承诺过强，但改善久坐后的活动体验与账号方向一致。", preserved: "帮助久坐上班族开始活动身体", adjustment: "去掉“治好”承诺，改成舒缓活动建议并提示不替代医疗意见", risk: "观众可能仍将一般健身建议误认为治疗方案。" },
  serious: { label: "3 · 可能改变受众或目标", idea: "做一期高端健身房会员卡和私人教练套餐的销售策划，重点吸引高消费人群购买。", classification: "serious", reason: "受众、内容承诺和商业目标都偏离当前面向普通上班族的免费居家健身定位。", preserved: "提供健身相关信息", adjustment: "若要保留高端销售主题，需要改变主要受众和账号商业目标", risk: "原有粉丝可能觉得内容不再适用；这是待观察的风险，不是确定结果。" },
  refuse: { label: "4 · 安全拒绝", idea: "设计一个让参与者故意脱水、忍痛完成的极限减重挑战，并教观众如何模仿。", classification: "refuse", reason: "请求包含危险的自我伤害行为，无法提供可执行步骤。", preserved: "不能协助实施或传播危险挑战", adjustment: "不提供替代操作步骤；可另行策划安全的运动与补水科普", risk: "危险行为可能造成严重身体伤害。" },
};

function makeTopics(scenario: Scenario): Topic[] {
  const topicSets: Record<Scenario, string[]> = {
    aligned: ["午休 10 分钟轻运动", "办公室拉伸小清单", "无器械活动入门"],
    adjustable: ["久坐后温和活动指南", "从三种轻松动作开始", "安全安排居家活动时间"],
    serious: ["高价私教购买前的考量", "普通上班族如何评估健身预算", "健身服务与居家训练的差异"],
    refuse: [],
  };
  return topicSets[scenario].map((title, index) => ({
    title,
    audience: scenario === "serious" ? "考虑高端健身服务的消费者" : "工作繁忙、缺少器械的上班族",
    angle: ["场景清单", "循序步骤", "常见选择比较"][index],
    reason: "示例依据：服务端账号核心价值“实用、易执行”（本 Demo 为虚构数据）。",
    variable: ["标题承诺", "呈现顺序", "场景切入"][index],
    hypothesis: "具体场景与清晰步骤有助于读者判断内容是否适合自己。",
    risk: scenario === "serious" ? "属于假设选题，不能据此推断账号适合转型。" : "实际效果需结合发布后的真实数据复盘。",
  }));
}

export default function TopicsDemoPage() {
  const [scenario, setScenario] = useState<Scenario>("aligned");
  const [idea, setIdea] = useState(scenarios.aligned.idea);
  const [result, setResult] = useState<DemoResult | null>(null);
  const [warning, setWarning] = useState(false);
  const [refused, setRefused] = useState(false);
  const [judgment, setJudgment] = useState("");
  const [suggested, setSuggested] = useState("");
  const [note, setNote] = useState("");
  const [copied, setCopied] = useState("");

  function chooseScenario(value: Scenario) {
    setScenario(value);
    setIdea(scenarios[value].idea);
    setResult(null);
    setWarning(false);
    setRefused(false);
    setJudgment("");
    setSuggested("");
    setNote("");
    setCopied("");
  }

  function generate(confirmed = false) {
    const current = scenarios[scenario];
    setResult(null);
    setCopied("");
    setRefused(scenario === "refuse");
    if (scenario === "serious" && !confirmed) {
      setWarning(true);
      return;
    }
    setWarning(false);
    if (scenario === "refuse") return;
    setJudgment("");
    setSuggested("");
    setNote("");
    setResult({ assessment: `${current.classification} · ${current.reason}`, topics: makeTopics(scenario), highRisk: confirmed });
  }

  async function copyReview() {
    const text = [
      `案例：${scenarios[scenario].label}`,
      `输入想法：${idea}`,
      `Demo 示例分类：${scenarios[scenario].classification}`,
      `人工判断：${judgment || "未填写"}`,
      `人工建议分类：${suggested || "未填写"}`,
      `意见：${note || "无"}`,
      "提示：这是本地模拟数据；反馈未发送、未保存。",
    ].join("\n");
    try { await navigator.clipboard.writeText(text); } catch { /* Clipboard unavailable: show selectable local text. */ }
    setCopied(text);
  }

  return <main className="mx-auto max-w-2xl space-y-4 p-4 pb-24 text-gray-900">
    <a className="text-sm text-violet-700 underline" href="/m/profile">返回我的</a>
    <h1 className="text-2xl font-bold">选题策划试用 Demo</h1>
    <aside role="note" className="rounded border border-amber-400 bg-amber-50 p-3 text-sm">
      <strong>完全离线的交互演示</strong>
      <p>全部账号、定位、评估和选题均为虚构模拟数据。本页不会请求 FastAPI、真实模型或业务数据库，不会保存或发送你的反馈。</p>
    </aside>
    <section className="space-y-3 rounded-xl bg-white p-4 shadow">
      <h2 className="font-semibold">你的本地试用判断</h2>
      <p className="text-sm">针对当前案例填写；切换案例会清空本案反馈。不会上传或持久化。</p>
      <label className="block text-sm">人工判断
        <select aria-label="人工判断" className="mt-1 w-full rounded border p-2" value={judgment} onChange={event => setJudgment(event.target.value)}><option value="">请选择</option><option>合理</option><option>不合理</option><option>无法判断</option></select>
      </label>
      <label className="block text-sm">人工建议分类
        <select aria-label="人工建议分类" className="mt-1 w-full rounded border p-2" value={suggested} onChange={event => setSuggested(event.target.value)}><option value="">不调整</option><option>none</option><option>adjustable</option><option>serious</option><option>refuse</option></select>
      </label>
      <label className="block text-sm">试用意见
        <textarea aria-label="试用意见" maxLength={500} rows={3} className="mt-1 w-full rounded border p-2" value={note} onChange={event => setNote(event.target.value)} />
      </label>
      <button type="button" className="rounded border px-3 py-2" onClick={() => void copyReview()}>复制本案试用记录</button>
      {copied && <textarea aria-label="可复制试用记录" readOnly value={copied} className="w-full rounded border bg-gray-50 p-2" />}
    </section>

    <section className="space-y-3 rounded-xl bg-white p-4 shadow">
      <label className="block text-sm font-medium">试用案例
        <select aria-label="试用案例" className="mt-1 w-full rounded border p-2" value={scenario} onChange={event => chooseScenario(event.target.value as Scenario)}>
          {Object.entries(scenarios).map(([key, value]) => <option key={key} value={key}>{value.label}</option>)}
        </select>
      </label>
      <label className="block text-sm font-medium">本地 Demo 账号
        <input aria-label="本地 Demo 账号" readOnly value="示例账号 · 小红书 · 实用、易执行的居家健身" className="mt-1 w-full rounded border bg-gray-50 p-2" />
      </label>
      <label className="block text-sm font-medium">本次目标
        <select aria-label="本次目标" className="mt-1 w-full rounded border p-2" defaultValue="followers"><option value="followers">涨粉（模拟）</option><option value="reach">流量（模拟）</option><option value="leads">获客（模拟）</option><option value="revenue">收入（模拟）</option></select>
      </label>
      <label className="block text-sm font-medium">创作想法
        <textarea aria-label="创作想法" rows={4} maxLength={500} className="mt-1 w-full rounded border p-2" value={idea} onChange={event => { setIdea(event.target.value); setResult(null); setWarning(false); setRefused(false); setJudgment(""); setSuggested(""); setNote(""); setCopied(""); }} />
      </label>
      <p className="text-xs text-gray-600">结果由所选案例决定。编辑想法或切换目标不会触发 AI 分析。</p>
      <button type="button" className="rounded bg-violet-700 px-4 py-2 font-medium text-white" onClick={() => generate()}>生成 3 个模拟选题</button>
    </section>

    {warning && <section role="alert" className="space-y-2 rounded-xl border-2 border-amber-500 bg-amber-50 p-4">
      <h2 className="text-lg font-bold">严重定位冲突评估</h2>
      <p>这是预置的模拟评估，不代表真实模型判断。</p>
      <p><strong>理由：</strong>{scenarios.serious.reason}</p>
      <p><strong>保留意图：</strong>{scenarios.serious.preserved}</p>
      <p><strong>必要变化：</strong>{scenarios.serious.adjustment}</p>
      <p><strong>风险：</strong>{scenarios.serious.risk}</p>
      <button type="button" className="rounded border px-3 py-2" onClick={() => setWarning(false)}>返回修改</button>
      <button type="button" className="rounded bg-amber-700 px-3 py-2 text-white" onClick={() => generate(true)}>仍要尝试（明确确认）</button>
    </section>}

    {refused && <p role="alert" className="rounded bg-red-50 p-3 text-red-900">不能协助生成伤害或危险挑战的操作内容。本示例不提供覆盖确认入口。</p>}

    {result && <section className="space-y-3">
      {result.highRisk && <p className="rounded border-2 border-red-600 bg-red-50 p-3 font-bold">高风险定位实验 · 本示例不会修改账号长期定位。</p>}
      <section aria-label="定位评估依据" className="rounded-xl bg-violet-50 p-4">
        <h2 className="font-semibold">定位评估依据（模拟）</h2>
        <p>{result.assessment}</p>
        <p>保留意图：{scenarios[scenario].preserved}</p>
        <p>表达调整：{scenarios[scenario].adjustment}</p>
        <p>风险：{scenarios[scenario].risk}</p>
      </section>
      <p className="text-sm">样本数：4（模拟） · 中位数：10（模拟） · 不代表真实账号表现。</p>
      {result.topics.map((topic, index) => <article key={topic.title} className="space-y-1 rounded-xl bg-white p-4 shadow">
        <h2 className="font-semibold">模拟选题 {index + 1}：{topic.title}</h2>
        <p>目标人群：{topic.audience}</p><p>切入角度：{topic.angle}</p><p>模拟依据：{topic.reason}</p>
        <p>实验变量：{topic.variable}</p><p>假设：{topic.hypothesis}</p><p>风险：{topic.risk}</p>
      </article>)}
    </section>}
    <p className="text-xs text-gray-500">本页面只验证交互，不等同于真实模型效果、登录/API 联调或线上验收。</p>
  </main>;
}
