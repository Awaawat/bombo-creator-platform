"use client";

import Link from 'next/link';
import { useEffect, useRef, useState } from 'react';
import { useParams, useRouter } from 'next/navigation';
import { WritingDetail, creatorApi } from '@/lib/creator-api';

type Draft = {title: string; body: string; hashtags: string[]};
function candidate(text: string): Draft | null {
  try {
    const value = JSON.parse(text);
    if (typeof value?.title === 'string' && typeof value.body === 'string' && Array.isArray(value.hashtags)
      && value.hashtags.every((tag: unknown) => typeof tag === 'string')) return value;
  } catch { /* Show an unavailable message for malformed history. */ }
  return null;
}

export default function CopywritingChat() {
  const {sessionId} = useParams<{sessionId:string}>();
  return <Conversation key={sessionId} id={sessionId} />;
}

function Conversation({id}: {id:string}) {
  const router = useRouter();
  const path = `/writing-sessions/${encodeURIComponent(id)}`;
  const [detail, setDetail] = useState<WritingDetail | null>(null);
  const [text, setText] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const [accepting, setAccepting] = useState(0);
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
      await creatorApi(`${path}/turns`, pending.current);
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
      <section className="sticky bottom-14 rounded-xl border bg-white p-3 shadow">
        <label className="text-sm">本轮要求<textarea aria-label="本轮要求" className="mt-1 w-full rounded-lg border p-2" rows={3} maxLength={4000}
          disabled={busy || !!accepting} value={text} onChange={e => setText(e.target.value)} placeholder={messages.length ? '保留事实，把开头改得更有悬念' : '按我的想法写一版初稿'} /></label>
        <button className="mt-2 w-full rounded-lg bg-gray-900 p-2 text-white disabled:opacity-50" disabled={!text.trim() || busy || !!accepting} onClick={send}>{busy ? '生成中…' : '发送'}</button>
      </section>}
  </main>;
}
