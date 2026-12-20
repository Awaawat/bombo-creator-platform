"use client";

import {useEffect, useRef, useState} from 'react';
import {useParams} from 'next/navigation';
import {downloadImageZip, imageApi, loadImageAsset, uploadImageFiles, type ImageSessionDetail} from '@/lib/image-api';

const inputClass = 'mt-1 w-full rounded-xl border p-3';

type Overlay = {content: string; x: number; y: number; fontSize: number; color: string};

function AssetPreview({assetId, index, overlay, ratio}: {assetId: number; index: number; overlay: Overlay; ratio: '3:4' | '1:1'}) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const [url, setUrl] = useState('');
  useEffect(() => { let active = true; loadImageAsset(assetId).then(value => { if (active) setUrl(value); else URL.revokeObjectURL(value); }).catch(() => undefined); return () => { active = false; if (url) URL.revokeObjectURL(url); }; }, [assetId]);
  useEffect(() => { if (!url || !canvas.current) return; const image = new Image(); image.onload = () => { const ctx = canvas.current?.getContext('2d'); if (!ctx || !canvas.current) return; canvas.current.width = 540; canvas.current.height = ratio === '3:4' ? 720 : 540; ctx.drawImage(image, 0, 0, canvas.current.width, canvas.current.height); ctx.fillStyle = overlay.color; ctx.font = `${Math.max(16, overlay.fontSize / 2)}px sans-serif`; ctx.textBaseline = 'top'; ctx.fillText(overlay.content, canvas.current.width * overlay.x / 100, canvas.current.height * overlay.y / 100); }; image.src = url; }, [url, overlay, ratio]);
  return url ? <canvas ref={canvas} className="w-full rounded-lg" aria-label={`生成预览 ${index + 1}`} /> : <p className="rounded bg-gray-100 p-4">正在读取底图…</p>;
}

function renderCanvas(image: HTMLImageElement, overlay: Overlay, ratio: '3:4' | '1:1'): Promise<Blob> {
  const canvas = document.createElement('canvas');
  canvas.width = 1080; canvas.height = ratio === '3:4' ? 1440 : 1080;
  const context = canvas.getContext('2d');
  if (!context) return Promise.reject(new Error('当前浏览器不支持 Canvas'));
  context.drawImage(image, 0, 0, canvas.width, canvas.height);
  context.fillStyle = overlay.color;
  context.font = `${overlay.fontSize}px sans-serif`;
  context.textBaseline = 'top';
  context.fillText(overlay.content, canvas.width * overlay.x / 100, canvas.height * overlay.y / 100);
  return new Promise((resolve, reject) => canvas.toBlob(blob => blob ? resolve(blob) : reject(new Error('无法导出图片')), 'image/jpeg', .92));
}

export default function ImageWorkbenchPage() {
  const {sessionId} = useParams<{sessionId: string}>();
  const id = encodeURIComponent(sessionId);
  const [detail, setDetail] = useState<ImageSessionDetail | null>(null);
  const [files, setFiles] = useState<File[]>([]);
  const [prompts, setPrompts] = useState<string[]>([]);
  const [overlays, setOverlays] = useState<Overlay[]>([]);
  const [error, setError] = useState('');
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  const [taskId, setTaskId] = useState('');
  const clientTaskIdRef = useRef('');
  const canvasRefs = useRef<Array<HTMLCanvasElement | null>>([]);

  useEffect(() => {
    let active = true;
    async function load() {
      const data = await imageApi<ImageSessionDetail>(`/image-sessions/${id}`);
      if (!active) return;
      setDetail(data);
      const refs = data.assets.filter(a => a.asset_type === 'reference').length;
      setPrompts(Array.from({length: refs}, () => ''));
      setOverlays(Array.from({length: refs}, () => ({content: '', x: 8, y: 8, fontSize: 48, color: '#ffffff'})));
      const activeTask = await imageApi<{task: {client_task_id: string; prompt_set: Array<{prompt: string}>} | null}>(`/image-sessions/${id}/tasks/active`);
      if (!active || !activeTask.task) return;
      setTaskId(activeTask.task.client_task_id);
      clientTaskIdRef.current = activeTask.task.client_task_id;
      setPrompts(activeTask.task.prompt_set.map(item => item.prompt));
      setStatus('已恢复正在运行的图片任务。');
      setBusy(true);
    }
    load().catch(e => { if (active) setError(e.message); });
    return () => { active = false; };
  }, [id]);

  useEffect(() => {
    if (!taskId || !busy || !detail) return;
    let active = true;
    async function poll() {
      for (let attempt = 0; attempt < 120 && active; attempt++) {
        await new Promise(resolve => setTimeout(resolve, 1000));
        const state = await imageApi<{status: string; error_message?: string}>(`/image-sessions/${id}/tasks/${taskId}`);
        if (state.status === 'complete') {
          const fresh = await imageApi<ImageSessionDetail>(`/image-sessions/${id}`);
          if (!active) return;
          setDetail(fresh); setTaskId(''); clientTaskIdRef.current = ''; setBusy(false); setStatus('底图生成完成，可以编辑文字并上传成品。'); return;
        }
        if (state.status === 'failed' || state.status === 'cancelled') {
          if (active) { setTaskId(''); clientTaskIdRef.current = ''; setBusy(false); setError(state.error_message || '图片生成失败，请稍后重试。'); setStatus(''); }
          return;
        }
      }
      if (active) { setBusy(false); setError('图片生成等待超时，请稍后查看任务状态。'); }
    }
    poll().catch(e => { if (active) { setBusy(false); setError(e.message); } });
    return () => { active = false; };
  }, [id, taskId, busy, detail]);

  async function uploadReferences() {
    if (!files.length || busy) return;
    setBusy(true); setError('');
    try {
      await uploadImageFiles(`/image-sessions/${id}/reference-images`, files);
      const data = await imageApi<ImageSessionDetail>(`/image-sessions/${id}`);
      setDetail(data); setFiles([]); setPrompts(data.assets.filter(a => a.asset_type === 'reference').map(() => ''));
      setOverlays(data.assets.filter(a => a.asset_type === 'reference').map(() => ({content: '', x: 8, y: 8, fontSize: 48, color: '#ffffff'})));
      setStatus('参考图已上传。');
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }

  async function generate() {
    if (!detail || prompts.some(p => !p.trim()) || busy) return;
    setBusy(true); setError(''); setStatus('生成任务已提交，正在等待图片…');
    try {
      const clientTaskId = taskId || clientTaskIdRef.current || crypto.randomUUID();
      clientTaskIdRef.current = clientTaskId;
      const task = await imageApi<{task_id: string}>(`/image-sessions/${id}/generate`, {client_task_id: clientTaskId, prompts});
      setTaskId(task.task_id);
    } catch (e) { setBusy(false); setError((e as Error).message); setStatus(''); }
  }

  async function downloadZip() {
    try { await downloadImageZip(id); } catch (e) { setError((e as Error).message); }
  }

  async function exportFinals() {
    if (!detail || busy) return;
    setBusy(true); setError('');
    try {
      const generated = detail.assets.filter(a => a.asset_type === 'generated');
      const files: File[] = [];
      for (let i = 0; i < generated.length; i++) {
        const image = new Image(); const objectUrl = await loadImageAsset(generated[i].id); image.src = objectUrl; await image.decode(); URL.revokeObjectURL(objectUrl);
        const blob = await renderCanvas(image, overlays[i] || {content: '', x: 8, y: 8, fontSize: 48, color: '#fff'}, detail.session.aspect_ratio);
        files.push(new File([blob], `image-${generated[i].ref_index || i + 1}.jpg`, {type: 'image/jpeg'}));
      }
      await uploadImageFiles(`/image-sessions/${id}/upload-final`, files);
      setStatus('成品图已保存，可导出 ZIP。');
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }

  if (!detail) return <main className="mx-auto max-w-lg p-5">{error ? <p role="alert">{error}</p> : '正在读取图片工作区…'}</main>;
  const references = detail.assets.filter(a => a.asset_type === 'reference');
  const generated = detail.assets.filter(a => a.asset_type === 'generated');
  return <main className="mx-auto max-w-lg space-y-5 p-5 pb-24">
    <h1 className="text-2xl font-bold">图片工作区</h1>
    <p className="text-sm text-gray-600">比例 {detail.session.aspect_ratio} · 最多 {detail.session.image_count} 张；中文由浏览器 Canvas 叠加。</p>
    {error && <p role="alert" className="rounded bg-red-50 p-3 text-red-800">{error}</p>}
    {status && <p role="status" className="rounded bg-green-50 p-3 text-green-800">{status}</p>}
    <section className="space-y-3 rounded-2xl bg-white p-4 shadow-sm">
      <h2 className="font-semibold">上传视觉参考图</h2>
      <input aria-label="参考图" type="file" accept="image/jpeg,image/png,image/webp" multiple disabled={busy} onChange={e => setFiles(Array.from(e.target.files || []))}/>
      <button className="w-full rounded-xl bg-gray-900 p-3 text-white disabled:opacity-40" disabled={!files.length || busy} onClick={uploadReferences}>上传参考图</button>
    </section>
    {!!references.length && <section className="space-y-4 rounded-2xl bg-white p-4 shadow-sm">
      <h2 className="font-semibold">逐张图片描述</h2>
      {references.map((ref, index) => <label key={ref.id} className="block text-sm">第 {index + 1} 张图片描述<textarea aria-label={`第 ${index + 1} 张图片描述`} className={inputClass} rows={3} value={prompts[index] || ''} onChange={e => setPrompts(p => p.map((v, i) => i === index ? e.target.value : v))}/></label>)}
      <button className="w-full rounded-xl bg-violet-700 p-3 text-white disabled:opacity-40" disabled={busy || prompts.some(p => !p.trim())} onClick={generate}>{busy ? '生成中…' : taskId ? '继续生成' : '开始生成'}</button>
    </section>}
    {!!generated.length && <section className="space-y-4 rounded-2xl bg-white p-4 shadow-sm">
      <h2 className="font-semibold">Canvas 文字叠加</h2>
      {generated.map((asset, index) => <article key={asset.id} className="space-y-2"><AssetPreview assetId={asset.id} index={index} overlay={overlays[index] || {content: '', x: 8, y: 8, fontSize: 48, color: '#fff'}} ratio={detail.session.aspect_ratio} /><label className="block text-sm">第 {index + 1} 张文字<input className={inputClass} value={overlays[index]?.content || ''} onChange={e => setOverlays(value => value.map((v, i) => i === index ? {...v, content: e.target.value} : v))}/></label><div className="grid grid-cols-3 gap-2"><label className="text-xs">横向 %<input type="number" min="0" max="100" className={inputClass} value={overlays[index]?.x ?? 8} onChange={e => setOverlays(value => value.map((v, i) => i === index ? {...v, x: Number(e.target.value)} : v))}/></label><label className="text-xs">纵向 %<input type="number" min="0" max="100" className={inputClass} value={overlays[index]?.y ?? 8} onChange={e => setOverlays(value => value.map((v, i) => i === index ? {...v, y: Number(e.target.value)} : v))}/></label><label className="text-xs">字号<input type="number" min="12" max="160" className={inputClass} value={overlays[index]?.fontSize ?? 48} onChange={e => setOverlays(value => value.map((v, i) => i === index ? {...v, fontSize: Number(e.target.value)} : v))}/></label></div></article>)}
      <button className="w-full rounded-xl bg-gray-900 p-3 text-white disabled:opacity-40" disabled={busy} onClick={exportFinals}>渲染并保存成品图</button>
      <button className="block w-full text-center text-violet-700" onClick={downloadZip}>下载成品 ZIP</button>
    </section>}
    <canvas ref={node => {canvasRefs.current[0] = node}} className="hidden" />
  </main>;
}
