"use client";

import Link from "next/link";
import { FormEvent, useEffect, useRef, useState } from "react";
import {
  Assessment,
  CreatorAccount,
  CreatorApiError,
  CreatorObjective,
  CreatorTopic,
  TopicsResponse,
  creatorApi,
} from "@/lib/creator-api";

const objectives: { value: CreatorObjective; label: string }[] = [
  { value: "reach", label: "流量" },
  { value: "followers", label: "涨粉" },
  { value: "leads", label: "获客" },
  { value: "revenue", label: "收入" },
];
const fieldLabels: Record<keyof Assessment, string> = {
  classification: "分类",
  conflict: "冲突",
  expression_only_adjustment_possible: "仅调整表达是否可行",
  preserved_intent: "保留意图",
  expression_adjustments: "表达调整",
  required_changes: "必要变化",
  conflict_reason: "冲突理由",
  risks: "风险",
};
const input = "w-full rounded-lg border border-gray-300 p-2 text-sm";

function AssessmentEvidence({ assessment }: { assessment: Assessment }) {
  return <section aria-label="定位评估依据" className="space-y-1 break-words text-sm">
    <p className="font-medium">这是模型评估，可能有误，请结合实际判断。</p>
    {Object.entries(fieldLabels).map(([key, label]) => {
      const value = assessment[key as keyof Assessment];
      const display = Array.isArray(value)
        ? value.join("、") || "无"
        : typeof value === "boolean" ? (value ? "是" : "否") : value || "无";
      return <p key={key}><strong>{label}：</strong>{display}</p>;
    })}
  </section>;
}

export default function TopicsPage() {
  const [accounts, setAccounts] = useState<CreatorAccount[]>([]);
  const [accountId, setAccountId] = useState(0);
  const [hasCoreValues, setHasCoreValues] = useState(false);
  const [idea, setIdea] = useState("");
  const [objective, setObjective] = useState<CreatorObjective>("followers");
  const [assessment, setAssessment] = useState<Assessment | null>(null);
  const [token, setToken] = useState("");
  const [result, setResult] = useState<TopicsResponse | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [failedConfirmation, setFailedConfirmation] = useState(false);
  const generation = useRef(0);
  const strategyGeneration = useRef(0);
  const stateKey = useRef("");

  useEffect(() => {
    let active = true;
    creatorApi<{ accounts: CreatorAccount[] }>("/accounts")
      .then((d) => {
        if (active) {
          setAccounts(d.accounts);
          setAccountId(d.accounts[0]?.id ?? 0);
        }
      })
      .catch((e) => {
        if (active) {
          setError(
            (e as Error).message.includes("请先登录")
              ? "请先登录，再使用选题策划。"
              : "暂时无法读取账号，请稍后重试。",
          );
        }
      })
      .finally(() => active && setLoading(false));
    return () => { active = false; };
  }, []);

  useEffect(() => {
    const key = `${accountId}:${idea}`;
    if (stateKey.current !== key) {
      stateKey.current = key;
      generation.current += 1;
      setBusy(false);
      setAssessment(null);
      setToken("");
      setResult(null);
      setFailedConfirmation(false);
      setError("");
    }
  }, [accountId, idea]);

  useEffect(() => {
    if (!accountId) { setHasCoreValues(false); return; }
    let active = true;
    const request = ++strategyGeneration.current;
    setLoading(true);
    setHasCoreValues(false);
    creatorApi<{ strategy: { strategy_version?: number; core_values?: { name?: string }[] } }>(`/accounts/${accountId}/strategy`)
      .then((d) => { if (active && request === strategyGeneration.current) setHasCoreValues(Boolean(d.strategy.strategy_version && d.strategy.core_values?.some((v) => v.name?.trim()))); })
      .catch((e) => {
        if (active && request === strategyGeneration.current) {
          setError(
            (e as Error).message.includes("请先登录")
              ? "请先登录，再使用选题策划。"
              : "暂时无法读取账号策略，请稍后重试。",
          );
        }
      })
      .finally(() => {
        if (active && request === strategyGeneration.current) setLoading(false);
      });
    return () => { active = false; };
  }, [accountId]);

  async function submit(e?: FormEvent, confirmation = false) {
    e?.preventDefault();
    if (!accountId || !hasCoreValues || !idea.trim() || busy) return;
    const request = ++generation.current;
    const requestIdea = idea;
    const requestAccount = accountId;
    setBusy(true);
    setError("");
    if (!confirmation) {
      setAssessment(null);
      setToken("");
      setResult(null);
      setFailedConfirmation(false);
    }
    try {
      const body = { idea: requestIdea, objective, ...(confirmation ? { confirmation_token: token } : {}) };
      const response = await creatorApi<TopicsResponse>(`/accounts/${requestAccount}/topics`, body);
      if (request !== generation.current) return;
      setResult(response); setAssessment(response.assessment ?? null); setToken(""); setFailedConfirmation(false);
    } catch (e) {
      if (request !== generation.current) return;
      const err = e as CreatorApiError;
      const detail = err?.detail as { status?: string; assessment?: Assessment; confirmation_token?: string } | undefined;
      if (!confirmation && err?.status === 409 && detail?.status === "idea_conflict" && detail.assessment && detail.confirmation_token) {
        setAssessment(detail.assessment); setToken(detail.confirmation_token);
      } else {
        setAssessment(null); setToken("");
        if (confirmation) { setFailedConfirmation(true); setError("确认生成失败；确认令牌已失效，不会自动重试。请显式重新评估后再决定是否确认。"); }
        else if (err?.message?.includes("请先登录")) setError("请先登录，再使用选题策划。");
        else if (err?.status === 422) setError("该想法无法继续处理，请修改内容后重试。");
        else setError("选题请求失败，请稍后重试。输入内容已保留，未自动重试。");
      }
    } finally {
      if (request === generation.current) setBusy(false);
    }
  }

  const account = accounts.find((a) => a.id === accountId);
  return <main className="space-y-4 p-4 pb-20">
    <Link href="/m/profile" className="text-sm text-violet-700">返回我的</Link>
    <h1 className="text-xl font-bold">选题策划</h1>
    <Link href="/m/copywriting" className="text-sm text-violet-700">跳过选题，直接写文案 →</Link>
    {error && <p role="alert" className="rounded bg-red-50 p-3 text-sm text-red-800">{error}{/登录/.test(error) && <> · <Link href="/login" className="underline">前往登录</Link></>}</p>}
    {loading && <p role="status">正在读取账号策略…</p>}
    {!loading && accounts.length === 0 && <p>暂无创作账号，请先<Link className="text-violet-700" href="/m/strategy">登记账号并设置策略</Link>。</p>}
    {accounts.length > 0 && <>
      <label className="block text-sm">
        账号
        <select
          aria-label="账号"
          className={input}
          value={accountId}
          onChange={(e) => {
            generation.current += 1;
            setBusy(false);
            setAssessment(null);
            setToken("");
            setResult(null);
            setFailedConfirmation(false);
            setAccountId(Number(e.target.value));
          }}
        >
          {accounts.map((a) => <option key={a.id} value={a.id}>{a.display_name} · {a.platform}</option>)}
        </select>
      </label>
      <label className="block text-sm">
        目标
        <select
          aria-label="目标"
          className={input}
          value={objective}
          onChange={(e) => {
            generation.current += 1;
            setBusy(false);
            setAssessment(null);
            setToken("");
            setResult(null);
            setFailedConfirmation(false);
            setObjective(e.target.value as CreatorObjective);
          }}
        >
          {objectives.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
      </label>
      <form className="space-y-3" onSubmit={(e) => submit(e)}>
        <label className="block text-sm">
          创作想法
          <textarea
            aria-label="创作想法"
            required
            maxLength={500}
            className={input}
            value={idea}
            onChange={(e) => {
              generation.current += 1;
              setBusy(false);
              setAssessment(null);
              setToken("");
              setResult(null);
              setFailedConfirmation(false);
              setIdea(e.target.value);
            }}
          />
        </label>
        <button disabled={busy || loading || !hasCoreValues || !idea.trim()} className="rounded bg-violet-600 px-4 py-2 text-white disabled:opacity-50">{busy ? "策划中…" : "生成 3 个选题"}</button>
      </form>
      {!loading && !hasCoreValues && <p>请先<Link className="text-violet-700" href="/m/strategy">补充核心价值和策略</Link>，设置后才能策划。</p>}
      <p className="text-xs text-gray-600">示例：为忙碌的上班族设计一份可执行的周末备餐清单。平台限制：选题仅供原创策划，请结合所选平台规范审核。</p>
    </>}
    {assessment?.classification === "serious" && token && <section className="space-y-2 rounded-xl border border-amber-400 bg-amber-50 p-4">
      <h2 className="font-bold">严重定位冲突评估</h2>
      <AssessmentEvidence assessment={assessment} />
      <button type="button" onClick={() => { setAssessment(null); setToken(""); }} className="rounded border px-3 py-2">修改想法</button>
      <button type="button" disabled={busy} onClick={() => void submit(undefined, true)} className="ml-2 rounded bg-amber-700 px-3 py-2 text-white">仍要尝试（明确确认）</button>
    </section>}
    {failedConfirmation && <button type="button" disabled={busy} onClick={() => void submit()} className="rounded border px-3 py-2">重新评估</button>}
    {result?.topics?.length === 3 && <section className="space-y-3">
      {result.assessment?.classification === "serious" && <div className="rounded-lg border-2 border-red-600 bg-red-50 p-3 font-bold text-red-800">高风险定位实验 · 不会自动改变账号长期定位。</div>}
      <p>账号：{account?.display_name} · 策略版本 V{result.strategy_version} · 目标：{objectives.find((o) => o.value === result.objective)?.label}</p>
      <p>基线样本数：{String((result.baseline as { count?: unknown }).count ?? "未知")} · 中位数：{JSON.stringify((result.baseline as { median?: unknown }).median ?? "未知")}</p>
      {result.assessment && <div className="rounded-xl bg-violet-50 p-4">
        <h2 className="mb-2 font-medium">定位评估依据</h2>
        <AssessmentEvidence assessment={result.assessment} />
      </div>}
      {result.limitations.map((limitation, i) => <p key={i} className="text-sm text-amber-800">{limitation}</p>)}
      {result.topics.map((topic: CreatorTopic, i) => <article key={`${i}-${topic.title}`} className="space-y-1 rounded-xl bg-white p-4 shadow">
        <h2 className="font-bold">{i + 1}. {topic.title}</h2><p>目标人群：{topic.audience}</p><p>角度：{topic.angle}</p><p>策略依据：{topic.strategy_reason}</p><p>实验变量：{topic.variable}</p><p>假设：{topic.hypothesis}</p><p>风险：{topic.risk}</p><p>风险级别：{topic.risk_level === "high" ? "高风险" : topic.risk_level}</p><p>实验类型：{topic.experiment_type}</p><p>核心价值：{topic.core_value}</p><p>参考：{JSON.stringify(topic.references)}</p>
        {result.source_batch_id && <Link className="inline-block py-2 font-medium text-violet-700" href={`/m/copywriting?account=${result.account_id}&batch=${result.source_batch_id}&index=${i}&idea=${encodeURIComponent(idea)}`}>用这个选题写文案 →</Link>}
      </article>)}
      <ResultFeedback />
    </section>}
  </main>;
}

function ResultFeedback() {
  const [feedbackChoice, setFeedbackChoice] = useState("");
  const [feedbackClass, setFeedbackClass] = useState("");
  const [feedbackNote, setFeedbackNote] = useState("");
  const [feedbackCopy, setFeedbackCopy] = useState("");

  async function copyFeedback() {
    const text = `评估判断：${feedbackChoice || "未选择"}\n建议分类：${feedbackClass || "未选择"}\n说明：${feedbackNote || "无"}\n此反馈仅在当前页面暂存，未提交服务器。`;
    try { await navigator.clipboard.writeText(text); setFeedbackCopy("已复制。此反馈未提交服务器。"); }
    catch { setFeedbackCopy(text); }
  }

  return <section className="space-y-2 rounded-xl bg-gray-50 p-4"><h2 className="font-medium">评估反馈（仅本页暂存）</h2><p className="text-sm">反馈未提交服务器。</p>
        <label>判断<select aria-label="评估判断" className={input} value={feedbackChoice} onChange={(e) => setFeedbackChoice(e.target.value)}><option value="">请选择</option><option value="reasonable">判断合理</option><option value="unreasonable">判断不合理</option></select></label>
        <label>建议分类<select aria-label="建议分类" className={input} value={feedbackClass} onChange={(e) => setFeedbackClass(e.target.value)}><option value="">不调整</option>{["none", "adjustable", "serious", "refuse"].map((v) => <option key={v} value={v}>{v}</option>)}</select></label>
        <label>说明<textarea aria-label="反馈说明" maxLength={500} className={input} value={feedbackNote} onChange={(e) => setFeedbackNote(e.target.value)} /></label>
        <button type="button" onClick={() => void copyFeedback()} className="rounded border px-3 py-2">复制反馈文本</button>
        {feedbackCopy && <textarea aria-label="可复制反馈文本" readOnly className={input} value={feedbackCopy} />}
  </section>;
}
