"use client";

import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { useParams, useRouter } from 'next/navigation';
import { StrategyCaseRef, StrategyConfirmationInput, StrategyPackage as StrategyPackageShape, WritingDetail, creatorApi, previewStrategy, confirmStrategy } from '@/lib/creator-api';

type Draft = {title: string; body: string; hashtags: string[]};
function candidate(text: string): Draft | null {
  try {
    const value = JSON.parse(text);
    if (typeof value?.title === 'string' && typeof value.body === 'string' && Array.isArray(value.hashtags)
      && value.hashtags.every((tag: unknown) => typeof tag === 'string')) return value;
  } catch { /* Show an unavailable message for malformed history. */ }
  return null;
}

// The strategy panel of T10.6.7: three steps, view preview -> confirm ->
// generate. The preview and the confirmation are explicit user actions; the
// generation request only carries the strategy parameters and the fingerprint
// after an explicit confirmation. Before T10.6.7 every send went straight to
// the plain turns request, so a session where the user never opened the panel
// must keep sending exactly the legacy body ({text, client_turn_id}).

const STRATEGY_ROLE_POLICY = JSON.stringify({
  positive_min_objective_reward: 0.60,
  positive_min_similarity: 0.0,
  contrast_max_objective_reward: 0.45,
  contrast_min_similarity: 0.50,
}, null, 0);

type StrategyPanelState = {
  previewing: boolean;
  preview: {params: Record<string, unknown>; fingerprint: string; package: StrategyPackageShape} | null;
  confirming: boolean;
  confirmed: {fingerprint: string; policy_snapshot_id: number | null; draft_session_id?: number; previewParams: Record<string, unknown>} | null;
  confirmError: string;
};

function initialStrategyState(): StrategyPanelState {
  return {previewing: false, preview: null, confirming: false, confirmed: null, confirmError: ''};
}

type StrategyCaseView = {
  role: string;
  label: string;
  cases: StrategyCaseRef[];
};

function caseTexts(item: StrategyCaseRef): string[] {
  const texts: string[] = [];
  if (item.role === 'edit') {
    texts.push(item.original_title ?? '', item.original_summary ?? '', item.edited_title ?? '', item.edited_summary ?? '');
  } else {
    texts.push(item.title ?? '', item.summary ?? '');
  }
  return texts.filter(Boolean);
}

function StrategyPanel({accountId, draftSessionId, idea, state, onChange}:
  {accountId: number; draftSessionId?: number; idea: string;
   state: StrategyPanelState; onChange: (next: Partial<StrategyPanelState>) => void}) {
  const [error, setError] = useState('');
  const [live, setLive] = useState(true);
  // The live flag closes both in-flight callbacks when the panel unmounts
  // (key={sessionId} remounts the conversation for another session): a
  // response from the old account must never land on the new one. The panel
  // state itself belongs to the parent (Conversation), so a remount resets it.
  useEffect(() => {
    setLive(true);
    return () => setLive(false);
  }, []);
  const previewParams = {
    role_policy: STRATEGY_ROLE_POLICY,
    target_text: idea,
    ...(draftSessionId ? {draft_session_id: draftSessionId} : {}),
  } as const;

  function openPreview() {
    if (state.previewing || state.preview || state.confirmed) return;
    onChange({previewing: true});
    setError('');
    // The preview query string is the server input of the fingerprint: the
    // confirmation and the generation send exactly these values back, so
    // the server can recompute the fingerprint and verify it.
    previewStrategy(accountId, previewParams)
      .then(preview => {
        if (!live) return;
        onChange({
          previewing: false,
          preview: {
            params: previewParams,
            fingerprint: preview.confirmation.fingerprint,
            package: preview.strategy_package,
          },
        });
      })
      .catch(e => {
        if (!live) return;
        onChange({previewing: false});
        // A failed preview leaves the panel unused: the next send falls back
        // to the legacy plain generation, it never blocks it.
        setError(e instanceof Error ? e.message : '策略预览失败，请稍后重试。');
      });
  }

  function confirm() {
    if (!state.preview || state.confirming || state.confirmed) return;
    onChange({confirming: true, confirmError: ''});
    setError('');
    const {params, fingerprint} = state.preview;
    // Idempotency: a second click is ignored while the first confirmation
    // request is in flight, and a confirmed panel never re-sends.
    const input: StrategyConfirmationInput = {fingerprint, role_policy: params.role_policy as string};
    if (draftSessionId) input.draft_session_id = draftSessionId;
    for (const key of Object.keys(params) as Array<keyof typeof params>) {
      if (key === 'role_policy') continue;
      (input as Record<string, unknown>)[key] = params[key];
    }
    confirmStrategy(accountId, input)
      .then(response => {
        if (!live) return;
        onChange({
          confirming: false,
          confirmed: {
            fingerprint,
            policy_snapshot_id: response.confirmation.policy_snapshot_id,
            draft_session_id: draftSessionId,
            previewParams: params,
          },
        });
      })
      .catch(e => {
        if (!live) return;
        // A failed confirmation keeps the preview content on screen so the
        // user can retry without re-reading the account again. Only the
        // error message is shown, never the raw error payload or any token.
        onChange({confirming: false});
        onChange({confirmError: e instanceof Error ? e.message : '策略确认失败，请稍后重试。'});
      });
  }

  if (!state.preview && !state.previewing && !state.confirmed) {
    return <section aria-label="策略面板" className="rounded-xl border bg-white p-3 text-sm shadow-sm">
      <button className="w-full rounded-lg bg-violet-700 p-2 text-white disabled:opacity-50" disabled={state.previewing} onClick={openPreview}>
        {state.previewing ? '正在读取策略…' : '查看策略依据'}
      </button>
      {error && <p role="alert" className="mt-2 text-red-700">{error}</p>}
    </section>;
  }
  const package_ = state.preview?.package ?? null;
  const groups: StrategyCaseView[] = package_ ? [
    {role: 'positive', label: '正向案例', cases: package_.positive_cases},
    {role: 'contrast', label: '对照案例', cases: package_.contrast_cases},
    {role: 'edit', label: '修改对', cases: package_.edit_cases},
  ] : [];
  return <section aria-label="策略面板" className="space-y-3 rounded-xl border bg-white p-3 text-sm shadow-sm">
    <h2 className="font-semibold">{package_ ? `查看策略依据：${package_.objective ?? '未命名目标'}` : '策略依据'}</h2>
    {state.preview?.fingerprint && <p className="text-xs text-gray-500">策略指纹（摘要）：<span className="break-all">{state.preview.fingerprint}</span></p>}
    {state.confirmed && <p className="text-xs text-emerald-700">策略已确认{state.confirmed.policy_snapshot_id !== null ? `（策略快照 ${state.confirmed.policy_snapshot_id}）` : ''}</p>}
    {package_ && <div className="space-y-2 text-xs text-gray-700">
      <p>决策时刻 {package_.decision_at} · 观察水位 {package_.observation_watermark} · 快照 {package_.policy_snapshot_id ?? '无'}</p>
      {groups.map(group => <div key={group.role}>
        <p className="font-semibold">{group.label} {group.cases.length} 条</p>
        {group.cases.length === 0 && <p className="text-gray-500">本次检索没有可用案例</p>}
        {group.cases.map((item, index) => {
          const text = caseTexts(item).join(' ｜ ');
          return <p key={item.case_id ?? `${group.role}-${index}`}>· {item.case_id ?? '未知'}（{item.role}）{text ? `：${text}` : ''}
            {typeof item.case_score === 'number' ? `，得分 ${item.case_score}` : ''}
            {item.maturity_status ? `，成熟度 ${item.maturity_status}` : ''}
            {`，偏好来源 ${item.preference_provenance ?? '未知'}`}
          </p>;
        })}
      </div>)}
      {(package_.limitations ?? []).filter(item => item.message).map((item, index) =>
        <p key={`${item.code}-${index}`} className="text-amber-700">{item.message}</p>)}
      {(package_.hard_constraints ?? []).map((constraint, index) =>
        <p key={`hard-${index}`}>硬约束：{constraint}</p>)}
    </div>}
    {state.preview && !state.confirmed && <button className="w-full rounded-lg bg-violet-700 p-2 text-white disabled:opacity-50" disabled={state.confirming}
      onClick={confirm}>{state.confirming ? '正在确认…' : '确认这个策略'}</button>}
    {state.confirmError && <p role="alert" className="text-red-700">{state.confirmError}</p>}
    {error && <p role="alert" className="text-red-700">{error}</p>}
  </section>;
}



export function Conversation({id}: {id:string}) {
  const router = useRouter();
  const path = `/writing-sessions/${encodeURIComponent(id)}`;
  const [detail, setDetail] = useState<WritingDetail | null>(null);
  const [text, setText] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [accepting, setAccepting] = useState(0);
  const [strategyState, setStrategyState] = useState<StrategyPanelState>(initialStrategyState);
  const strategySession = useRef<string | undefined>(undefined);
  const strategyAccount = useRef<number | undefined>(undefined);
  // The panel belongs to one (session, account) pair: switching to another
  // draft (the component is rebuilt by key={sessionId}, or the loaded detail
  // names another account) clears the confirmed fingerprint, the preview and
  // the confirmation mark, and the send falls back to the legacy plain
  // generation request.
  useEffect(() => {
    if (!detail) return;
    const accountId = detail.session.account_id;
    if (strategySession.current !== id || strategyAccount.current !== accountId) {
      strategySession.current = id;
      strategyAccount.current = accountId;
      setStrategyState(initialStrategyState());
    }
  }, [id, detail]);
  const pending = useRef<{text:string; client_turn_id:string} | null>(null);
  const active = useRef(true);

  useEffect(() => {
    active.current = true;
    let live = true;
    creatorApi<WritingDetail>(path).then(data => { if (live) setDetail(data); })
      .catch(e => { if (live) setError(e.message); });
    return () => { live = false; active.current = false; };
  }, [path]);

  async function send() {
    const input = text.trim();
    if (!input || busy || accepting) return;
    setBusy(true);
    setError('');
    try {
      if (pending.current?.text !== input) pending.current = {text:input, client_turn_id:crypto.randomUUID()};
      // Strategy gate: after an explicit confirmation the very same strategy
      // parameters of the preview plus the fingerprint travel with the turn,
      // so the server can rebuild the package and open the confirmation gate
      // before any model is called. A preview without confirmation is never
      // a strategy request: it is refused here on the client side instead.
      const confirmed = strategyState.confirmed;
      if (strategyState.preview && !confirmed) {
        setError('请先确认策略再生成');
        setBusy(false);
        return;
      }
      const body = confirmed
        ? {
          ...pending.current,
          ...confirmed.previewParams,
          draft_session_id: confirmed.draft_session_id ?? Number(id),
          strategy_package_fingerprint: confirmed.fingerprint,
        }
        : pending.current;
      await creatorApi(`${path}/turns`, body);
      const data = await creatorApi<WritingDetail>(path);
      setDetail(data);
      pending.current = null;
      setText('');
    } catch (reason) {
      const e = reason as Error & {status?:number};
      setError(e.message || '发送失败，请重试。');
      if (e.status && pending.current) {
        // Only abandon the ID once the server confirms a terminal failure.
        const request = pending.current;
        try {
          const data = await creatorApi<WritingDetail>(path);
          setDetail(data);
          const turn = data.messages.find(m => m.client_turn_id === request.client_turn_id);
          if (turn && ['failed','cancelled'].includes(turn.state)) pending.current = null;
        } catch { /* Keep the original request on ambiguous transport failures. */ }
      }
    } finally { setBusy(false); }
  }

  async function accept(messageId:number) {
    if (busy || accepting) return;
    setAccepting(messageId);
    setError('');
    try {
      await creatorApi(`${path}/accept`, {agent_message_id:messageId});
      if (active.current) router.push(`/m/copywriting/${id}/workbench`);
    } catch (e) { setError((e as Error).message); setAccepting(0); }
  }

  if (!detail) return <main className="mx-auto max-w-lg p-5">{error ? <p role="alert">{error}</p> : '正在读取文案会话…'}</main>;
  const {session,messages} = detail;
  return <main className="mx-auto max-w-lg space-y-4 break-words p-5 pb-24">
    <Link href="/m/copywriting" className="text-sm text-violet-700">← 文案列表与新建</Link>
    <h1 className="text-xl font-bold">多轮打磨文案</h1>
    <section className="rounded-xl bg-white p-4 text-sm shadow-sm">
      <p className="text-violet-700">{session.skill_snapshot?.name ?? '不使用 Skill'}</p>
      {session.source_topic && <h2 className="mt-2 font-semibold">{session.source_topic.title}</h2>}
      <p className="mt-2 whitespace-pre-wrap">{session.idea}</p>
    </section>
    <section aria-label="对话记录" className="space-y-3">
      {messages.map(m => {
        const assistant = m.role === 'assistant';
        const draft = assistant && m.state === 'complete' ? candidate(m.text) : null;
        return <article key={m.id} className={assistant ? 'rounded-xl bg-white p-4 shadow-sm' : 'ml-8 rounded-xl bg-violet-50 p-4'}>
          <p className="mb-1 text-xs text-gray-500">{assistant ? 'Agent 候选' : '你的要求'}
            {m.state !== 'complete' && (m.state === 'running' ? ' · 处理中' : ' · 未生成')}</p>
          {draft ? <><h3 className="font-semibold">{draft.title}</h3><p className="my-2 whitespace-pre-wrap">{draft.body}</p>
            <p className="text-sm text-violet-700">{draft.hashtags.join(' ')}</p>
            {!session.head_version_id && <button className="mt-3 rounded-lg bg-violet-700 px-3 py-2 text-sm text-white disabled:opacity-50"
              disabled={busy || !!accepting} onClick={() => accept(m.id)}>{accepting === m.id ? '正在复制…' : '复制到工作区'}</button>}
          </> : <p className="whitespace-pre-wrap">{assistant ? '这条候选内容不可用' : m.text}</p>}
        </article>;
      })}
    </section>
    {error && <p role="alert" className="rounded bg-red-50 p-3 text-sm text-red-800">{error}</p>}
    {session.head_version_id ? <Link className="block rounded-xl bg-violet-700 p-3 text-center text-white" href={`/m/copywriting/${id}/workbench`}>继续编辑已采纳稿件</Link> :
      <>
      <StrategyPanel accountId={session.account_id} draftSessionId={session.id} idea={session.idea}
        state={strategyState}
        onChange={next => setStrategyState(prev => ({...prev, ...next}))} />
      <section className="sticky bottom-14 rounded-xl border bg-white p-3 shadow">
        <label className="text-sm">本轮要求<textarea aria-label="本轮要求" className="mt-1 w-full rounded-lg border p-2" rows={3} maxLength={4000}
          disabled={busy || !!accepting} value={text} onChange={e => setText(e.target.value)} placeholder={messages.length ? '保留事实，把开头改得更有悬念' : '按我的想法写一版初稿'} /></label>
        <button className="mt-2 w-full rounded-lg bg-gray-900 p-2 text-white disabled:opacity-50" disabled={!text.trim() || busy || !!accepting} onClick={send}>{busy ? '生成中…' : '发送'}</button>
      </section>
      </>}
  </main>;
}
