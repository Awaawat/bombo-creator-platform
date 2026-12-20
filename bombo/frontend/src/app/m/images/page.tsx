"use client";

import Link from 'next/link';
import {useEffect, useState} from 'react';
import {useRouter} from 'next/navigation';
import {creatorApi, type DraftVersion, type WritingSession} from '@/lib/creator-api';
import {imageApi, type ImageSession} from '@/lib/image-api';

export default function ImagesStartPage() {
  const router = useRouter();
  const [session, setSession] = useState<WritingSession | null>(null);
  const [versions, setVersions] = useState<DraftVersion[]>([]);
  const [versionId, setVersionId] = useState(0);
  const [ratio, setRatio] = useState<'3:4' | '1:1'>('3:4');
  const [count, setCount] = useState(3);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const id = new URLSearchParams(window.location.search).get('session');
    if (!id) { setError('请从文案工作台进入图片工作区。'); return; }
    creatorApi<{session: WritingSession; versions: DraftVersion[]}>(`/writing-sessions/${id}`)
      .then(data => {
        setSession(data.session);
        const userVersions = data.versions.filter(v => v.source === 'user');
        setVersions(userVersions);
        setVersionId(data.session.head_version_id ?? userVersions.at(-1)?.id ?? 0);
        if (!userVersions.length) setError('请先保存一份用户定稿，再生成图片。');
      })
      .catch(e => setError(e.message));
  }, []);

  async function create() {
    if (!versionId || !session || busy) return;
    setBusy(true); setError('');
    try {
      const result = await imageApi<{session: ImageSession}>('/image-sessions', {
        draft_version_id: versionId, aspect_ratio: ratio, image_count: count,
        provider: 'openai', model_id: 'gpt-image-1',
      });
      router.push(`/m/images/${result.session.id}`);
    } catch (e) { setError((e as Error).message); setBusy(false); }
  }

  return <main className="mx-auto max-w-lg space-y-5 p-5 pb-24 text-gray-900">
    <header className="flex items-center justify-between"><h1 className="text-2xl font-bold">图片工作区</h1><Link href="/m/image-settings" className="text-sm text-violet-700">图像模型设置</Link></header>
    <p className="text-sm text-gray-600">选择用户定稿后，上传视觉参考图，再逐张生成并叠加中文文字。</p>
    {error && <p role="alert" className="rounded bg-red-50 p-3 text-red-800">{error}</p>}
    {session && versions.length > 0 && <fieldset disabled={busy} className="space-y-4 rounded-2xl bg-white p-4 shadow-sm">
      <label className="block text-sm">用于生图的用户定稿<select aria-label="用户定稿" className="mt-1 w-full rounded-xl border p-3" value={versionId} onChange={e => setVersionId(Number(e.target.value))}>
        {versions.map(v => <option key={v.id} value={v.id}>V{v.id} · {v.title}</option>)}
      </select></label>
      <label className="block text-sm">图片比例<select aria-label="图片比例" className="mt-1 w-full rounded-xl border p-3" value={ratio} onChange={e => setRatio(e.target.value as '3:4' | '1:1')}>
        <option value="3:4">3:4 · 竖版</option><option value="1:1">1:1 · 方形</option>
      </select></label>
      <label className="block text-sm">图片数量<select aria-label="图片数量" className="mt-1 w-full rounded-xl border p-3" value={count} onChange={e => setCount(Number(e.target.value))}>
        {[1,2,3,4].map(n => <option key={n} value={n}>{n} 张</option>)}
      </select><span className="mt-1 block text-xs text-gray-500">当前 OpenAI 图像模型最多接受 4 张视觉参考图。</span></label>
      <button className="w-full rounded-xl bg-violet-700 py-3 font-semibold text-white disabled:opacity-40" disabled={!versionId || busy} onClick={create}>{busy ? '创建中…' : '创建图片工作区'}</button>
    </fieldset>}
  </main>;
}
