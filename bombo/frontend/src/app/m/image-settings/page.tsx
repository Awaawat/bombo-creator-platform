"use client";

import {useEffect, useState} from 'react';
import {imageApi} from '@/lib/image-api';

type Credential = {provider: string; model_id: string};

export default function ImageSettingsPage() {
  const [credentials, setCredentials] = useState<Credential[]>([]);
  const [provider, setProvider] = useState('openai');
  const [modelId, setModelId] = useState('gpt-image-1');
  const [apiKey, setApiKey] = useState('');
  const [status, setStatus] = useState('');
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    imageApi<{credentials: Credential[]}>('/settings/api-credentials').then(data => setCredentials(data.credentials)).catch(e => setError(e.message));
  }, []);

  async function save() {
    if (!apiKey.trim() || busy) return;
    setBusy(true); setError(''); setStatus('');
    try {
      await imageApi('/settings/api-credentials', {provider, api_key: apiKey.trim(), model_id: modelId.trim()}, 'PUT');
      setCredentials(value => [...value.filter(item => item.provider !== provider), {provider, model_id: modelId}]);
      setApiKey(''); setStatus('已保存。密钥只在服务端加密保存，不会回显。');
    } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
  }

  return <main className="mx-auto max-w-lg space-y-5 p-5 pb-24">
    <h1 className="text-2xl font-bold">图像模型设置</h1>
    <p className="text-sm text-gray-600">配置你自己的图像模型 API Key。BOMBO 不会把密钥发送到浏览器之外的其他地方，也不会在页面回显。</p>
    {error && <p role="alert" className="rounded bg-red-50 p-3 text-red-800">{error}</p>}
    {status && <p role="status" className="rounded bg-green-50 p-3 text-green-800">{status}</p>}
    <section className="space-y-4 rounded-2xl bg-white p-4 shadow-sm">
      <label className="block text-sm">供应商<select aria-label="供应商" className="mt-1 w-full rounded-xl border p-3" value={provider} onChange={e => setProvider(e.target.value)}><option value="openai">OpenAI</option><option value="stability">Stability</option></select></label>
      <label className="block text-sm">模型 ID<input aria-label="模型 ID" className="mt-1 w-full rounded-xl border p-3" value={modelId} onChange={e => setModelId(e.target.value)}/></label>
      <label className="block text-sm">API Key<input aria-label="API Key" type="password" autoComplete="off" className="mt-1 w-full rounded-xl border p-3" value={apiKey} onChange={e => setApiKey(e.target.value)} placeholder="只在提交时发送"/></label>
      <button className="w-full rounded-xl bg-gray-900 p-3 text-white disabled:opacity-40" disabled={!apiKey.trim() || busy} onClick={save}>{busy ? '保存中…' : '保存图像模型设置'}</button>
    </section>
    <section className="rounded-2xl bg-gray-50 p-4"><h2 className="font-semibold">已配置供应商</h2>{credentials.length ? <ul className="mt-2 space-y-1 text-sm">{credentials.map(item => <li key={item.provider}>{item.provider} · {item.model_id} · 已连接</li>)}</ul> : <p className="mt-2 text-sm text-gray-500">尚未配置。</p>}</section>
  </main>;
}
