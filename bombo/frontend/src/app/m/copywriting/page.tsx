"use client";

import Link from 'next/link';
import {useEffect, useState} from 'react';
import {useRouter} from 'next/navigation';
import {CreatorAccount, CreatorTopic, WritingSession, WritingSkill, creatorApi} from '@/lib/creator-api';

type Source = {source_batch_id: number; source_topic_index: number};
const field = 'mt-2 w-full rounded-xl border bg-white p-3 text-base';

export default function CopywritingStart() {
  const router = useRouter();
  const [accounts, setAccounts] = useState<CreatorAccount[]>([]);
  const [skills, setSkills] = useState<WritingSkill[]>([]);
  const [sessions, setSessions] = useState<WritingSession[]>([]);
  const [accountId, setAccountId] = useState(0);
  const [source, setSource] = useState<Source | null>(null);
  const [idea, setIdea] = useState('');
  const [skillId, setSkillId] = useState('');
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    const params = new URLSearchParams(window.location.search);
    Promise.all([creatorApi<{accounts: CreatorAccount[]}>('/accounts'), creatorApi<{skills: WritingSkill[]}>('/writing-skills')])
      .then(([a,s]) => {
        if (!active) return;
        const account = a.accounts.find(x => x.id === Number(params.get('account')));
        setAccounts(a.accounts);
        setSkills(s.skills);
        setAccountId(account?.id ?? a.accounts[0]?.id ?? 0);
        if (params.has('batch') || params.has('index')) {
          const batch = Number(params.get('batch'));
          const index = params.get('index') ?? '';
          if (account && Number.isSafeInteger(batch) && batch > 0 && /^[012]$/.test(index)) {
            const selected = {source_batch_id: batch, source_topic_index: Number(index)};
            setSource(selected);
            creatorApi<{idea:string;topic:CreatorTopic}>(`/topic-batches/${batch}?index=${index}`)
              .then(result=>{if(active){setIdea(result.idea);setSource(selected)}})
              .catch(()=>{if(active){setSource(null);setError('选题链接已失效或不可访问，请直接描述创作想法。')}});
          } else setError('选题链接已失效，请重新选择题卡或直接创作。');
        }
      }).catch(e => { if (active) setError(e.message); })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (!accountId) return;
    let active = true;
    creatorApi<{sessions: WritingSession[]}>(`/writing-sessions?account_id=${accountId}`)
      .then(data => { if (active) setSessions(data.sessions.filter(s => s.account_id === accountId)); })
      .catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [accountId]);

  async function start() {
    if (!accountId || !idea.trim() || busy) return;
    setBusy(true);
    setError('');
    try {
      const {session} = await creatorApi<{session: WritingSession}>('/writing-sessions', {
        account_id: accountId, idea: idea.trim(), ...(skillId ? {skill_id: Number(skillId)} : {}), ...source,
      });
      router.push(`/m/copywriting/${session.id}`);
    } catch (e) { setError((e as Error).message); setBusy(false); }
  }

  return <main className="mx-auto max-w-lg space-y-5 p-5 pb-24 text-gray-900">
    <header className="flex items-center justify-between"><h1 className="text-2xl font-bold">写文案</h1>
      <Link href="/m/writing-skills" className="text-sm text-violet-700">管理写作 Skill</Link></header>
    {error && <p role="alert" className="text-red-700">{error}</p>}
    {loading ? <p>正在读取创作账号…</p> : !accounts.length ?
      <Link href="/m/strategy" className="text-violet-700">添加创作账号</Link> : <>
      <fieldset disabled={busy} className="space-y-4 rounded-2xl bg-white p-4 text-sm shadow-sm">
        <label className="block">创作账号<select aria-label="创作账号" className={field} value={accountId} onChange={e => {
          setSessions([]); setIdea(''); setSkillId(''); setSource(null); setError('');
          window.history.replaceState({}, '', '/m/copywriting');
          setAccountId(Number(e.target.value));
        }}>{accounts.map(a => <option key={a.id} value={a.id}>{a.display_name}</option>)}</select></label>
        <div className="flex justify-between rounded-xl bg-violet-50 p-3 text-violet-800">
          {source ? <>已选第 {source.source_topic_index + 1} 张题卡<button onClick={() => setSource(null)}>移除选题</button></> :
            <>直接创作<Link href="/m/topics">去选题 →</Link></>}
        </div>
        <label className="block">创作想法<textarea aria-label="创作想法" className={field} rows={6} maxLength={4000} value={idea}
          onChange={e => setIdea(e.target.value)} placeholder="想写谁的故事？说说真实经历、冲突和你希望读者记住的细节。" /></label>
        <label className="block">写作 Skill<select aria-label="写作 Skill" className={field} value={skillId} onChange={e => setSkillId(e.target.value)}>
          <option value="">不使用 Skill</option>{skills.map(s => <option key={s.id} value={s.id}>{s.name} · {s.owner_user_id === null ? '内置' : '我的'}</option>)}
        </select></label>
        <p className="text-xs text-gray-500">切换账号会清空本次输入。开始对话后，想法和 Skill 仅用于这一篇。</p>
        <button className="w-full rounded-xl bg-violet-700 py-3 font-semibold text-white disabled:opacity-40" disabled={!idea.trim() || busy} onClick={start}>开始对话</button>
      </fieldset>
      {sessions.length > 0 && <section className="space-y-2"><h2 className="font-semibold">继续创作</h2>
        {sessions.map(s => <Link key={s.id} className="block rounded-xl bg-white p-4" href={`/m/copywriting/${s.id}${s.head_version_id ? '/workbench' : ''}`}>
          <span className="block truncate">{s.idea}</span><span className="text-xs text-violet-700">{s.head_version_id ? '编辑工作区' : '继续对话'} →</span>
        </Link>)}
      </section>}
    </>}
  </main>;
}
