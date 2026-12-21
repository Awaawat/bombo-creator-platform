export type ImageAsset = {
  id: number;
  asset_type: 'reference' | 'generated' | 'final';
  mime_type: string;
  byte_size: number;
  ref_index: number | null;
  prompt?: string | null;
  created_at?: string;
};

export type ImageSession = {
  id: number;
  draft_version_id: number;
  aspect_ratio: '3:4' | '1:1';
  image_count: number;
  status: 'active' | 'archived';
  provider: string | null;
  model_id: string | null;
};

export type ImageSessionDetail = {session: ImageSession; assets: ImageAsset[]};
export type ImageTask = {id: number; status: 'running' | 'complete' | 'failed' | 'cancelled'; generated_asset_ids: number[] | null; error_message?: string | null};

async function parse<T>(response: Response): Promise<T> {
  const data = await response.json().catch(() => null);
  if (!response.ok) throw new Error(typeof data?.detail === 'string' ? data.detail : `图片请求失败（${response.status}）`);
  return data as T;
}

function authHeaders(): HeadersInit {
  const token = localStorage.getItem('bombo_token');
  if (!token) throw new Error('请先登录，再使用图片工作区');
  return {Authorization: `Bearer ${token}`};
}

export async function imageApi<T>(path: string, body?: unknown, method = 'POST'): Promise<T> {
  const headers = authHeaders();
  const response = await fetch(`/api/creator${path}`, {
    method: body === undefined ? 'GET' : method,
    headers: body === undefined ? headers : {...headers, 'Content-Type': 'application/json'},
    ...(body === undefined ? {} : {body: JSON.stringify(body)}),
  });
  return parse<T>(response);
}

export async function uploadImageFiles<T>(path: string, files: File[]): Promise<T> {
  const form = new FormData();
  files.forEach(file => form.append('files', file, file.name));
  const response = await fetch(`/api/creator${path}`, {method: 'POST', headers: authHeaders(), body: form});
  return parse<T>(response);
}

export async function loadImageAsset(assetId: number): Promise<string> {
  const response = await fetch(`/api/creator/image-assets/${assetId}/content`, {headers: authHeaders()});
  if (!response.ok) throw new Error(`图片读取失败（${response.status}）`);
  return URL.createObjectURL(await response.blob());
}

export async function downloadImageZip(sessionId: string): Promise<void> {
  const response = await fetch(`/api/creator/image-sessions/${encodeURIComponent(sessionId)}/export`, {headers: authHeaders()});
  if (!response.ok) throw new Error(`图片导出失败（${response.status}）`);
  const url = URL.createObjectURL(await response.blob());
  const anchor = document.createElement('a');
  anchor.href = url; anchor.download = `bombo-images-${sessionId}.zip`; anchor.click();
  URL.revokeObjectURL(url);
}
