"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { creatorApi, CreatorAccount } from "@/lib/creator-api";

type Reference = {
  id: number;
  source_id: string;
  card: {
    title: string;
    author: string | null;
    channel: string | null;
    topic: string | null;
    insight: string | null;
    visual_style: string | null;
    metrics: {
      views: number | null;
      likes: number | null;
      favorites: number | null;
      comments: number | null;
    };
  };
  preferences: {
    intent: string;
    positive: string[];
    negative: string[];
    note: string;
  };
  updated_at: string;
};
const labels: Record<string, string> = {
  topic: "选题",
  title: "标题",
  cover: "封面",
  structure: "结构",
  tone: "语气",
  audience: "目标人群",
  clickbait: "标题夸张",
  advertising: "广告感强",
  off_brand: "不符合账号定位",
  visual_noise: "画面杂乱",
  low_density: "信息密度低",
  unreliable: "内容不可信",
};
const intentLabels: Record<string, string> = {
  inspiration: "找灵感",
  research: "仅供研究",
  avoid: "避开",
};
export default function ReferencesPage() {
  const [accounts, setAccounts] = useState<CreatorAccount[]>([]);
  const [aid, setAid] = useState(0);
  const [references, setReferences] = useState<Reference[]>([]);
  const [status, setStatus] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(0);
  const [query, setQuery] = useState("");
  const [intent, setIntent] = useState("");
  useEffect(() => {
    creatorApi<{ accounts: CreatorAccount[] }>("/accounts")
      .then((data) => {
        const bilibili = data.accounts.filter(
          (account) => account.platform === "bilibili",
        );
        setAccounts(bilibili);
        setAid(bilibili[0]?.id || 0);
      })
      .catch((error) => setStatus(error.message))
      .finally(() => setLoading(false));
  }, []);
  useEffect(() => {
    if (!aid) {
      setReferences([]);
      return;
    }
    let active = true;
    setLoading(true);
    const params = new URLSearchParams({
      account_id: String(aid),
      limit: "50",
    });
    if (query.trim()) params.set("q", query.trim());
    if (intent) params.set("intent", intent);
    creatorApi<{ references: Reference[] }>(`/references/search?${params}`)
      .then((data) => {
        if (active) setReferences(data.references);
      })
      .catch((error) => {
        if (active) setStatus(error.message);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [aid, query, intent]);
  async function remove(id: number) {
    setBusy(id);
    setStatus("");
    try {
      await creatorApi(`/references/${id}`, undefined, "DELETE");
      setReferences((items) => items.filter((item) => item.id !== id));
      setStatus("已移除参考卡。");
    } catch (error) {
      setStatus((error as Error).message);
    } finally {
      setBusy(0);
    }
  }
  return (
    <div className="space-y-4 p-4 pb-20">
      <Link href="/m/profile" className="text-sm text-violet-700">
        返回我的
      </Link>
      <h1 className="text-xl font-bold">参考内容库</h1>
      <p className="text-sm text-gray-600">
        每个账号独立保存参考快照与偏好，供后续创作研究。
      </p>
      {status && (
        <p
          role="status"
          className="rounded bg-violet-50 p-3 text-sm text-violet-800"
        >
          {status}
        </p>
      )}
      {accounts.length > 0 && (
        <>
          <label className="block text-sm">
            当前账号
            <select
              className="mt-1 w-full rounded-lg border bg-white p-2"
              value={aid}
              onChange={(e) => setAid(Number(e.target.value))}
            >
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.display_name} · {a.platform}
                </option>
              ))}
            </select>
          </label>
          <div className="grid grid-cols-2 gap-2">
            <input
              aria-label="搜索参考内容"
              className="rounded-lg border bg-white p-2 text-sm"
              placeholder="搜索标题、选题或备注"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <select
              aria-label="按用途筛选"
              className="rounded-lg border bg-white p-2 text-sm"
              value={intent}
              onChange={(e) => setIntent(e.target.value)}
            >
              <option value="">全部用途</option>
              <option value="inspiration">找灵感</option>
              <option value="research">仅研究</option>
              <option value="avoid">避开</option>
            </select>
          </div>
        </>
      )}
      {loading ? (
        <p>正在加载…</p>
      ) : accounts.length === 0 ? (
        <Link href="/m/strategy" className="text-violet-700">
          先登记账号价值定位
        </Link>
      ) : references.length === 0 ? (
        <p className="rounded-xl bg-white p-4 text-sm text-gray-600">
          还没有参考内容。打开 B 站视频详情后，可以保存到账号参考库。
        </p>
      ) : (
        references.map((item) => (
          <article
            key={item.id}
            className="space-y-3 rounded-xl bg-white p-4 shadow-sm"
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <p className="font-semibold">{item.card.title}</p>
                <p className="mt-1 text-xs text-gray-500">
                  {item.card.author || "未知作者"} ·{" "}
                  {item.card.channel || "未分类"} ·{" "}
                  {intentLabels[item.preferences.intent] ||
                    item.preferences.intent}
                </p>
              </div>
              <Link
                href={`/m/video/${encodeURIComponent(item.source_id)}`}
                className="shrink-0 text-xs text-violet-700"
              >
                查看视频
              </Link>
            </div>
            {item.card.topic && (
              <p className="text-sm">
                <span className="text-gray-500">选题：</span>
                {item.card.topic}
              </p>
            )}
            {item.card.insight && (
              <p className="whitespace-pre-wrap text-sm text-gray-700">
                {item.card.insight}
              </p>
            )}
            <p className="text-xs text-gray-500">
              阅读 {item.card.metrics.views?.toLocaleString() ?? "未知"} · 点赞{" "}
              {item.card.metrics.likes?.toLocaleString() ?? "未知"} · 收藏{" "}
              {item.card.metrics.favorites?.toLocaleString() ?? "未知"} · 评论{" "}
              {item.card.metrics.comments?.toLocaleString() ?? "未知"}
            </p>
            {(item.preferences.positive.length > 0 ||
              item.preferences.negative.length > 0) && (
              <div className="flex flex-wrap gap-1">
                {item.preferences.positive.map((key) => (
                  <span
                    key={`p-${key}`}
                    className="rounded-full bg-emerald-50 px-2 py-1 text-xs text-emerald-800"
                  >
                    喜欢 {labels[key] || key}
                  </span>
                ))}
                {item.preferences.negative.map((key) => (
                  <span
                    key={`n-${key}`}
                    className="rounded-full bg-rose-50 px-2 py-1 text-xs text-rose-800"
                  >
                    避开 {labels[key] || key}
                  </span>
                ))}
              </div>
            )}
            {item.preferences.note && (
              <p className="text-sm text-gray-600">
                备注：{item.preferences.note}
              </p>
            )}
            <div className="flex items-center justify-between border-t pt-2">
              <time className="text-xs text-gray-400">
                标记于 {new Date(item.updated_at).toLocaleString()}
              </time>
              <button
                type="button"
                disabled={busy === item.id}
                onClick={() => void remove(item.id)}
                className="text-xs text-rose-700"
              >
                {busy === item.id ? "移除中…" : "移除参考"}
              </button>
            </div>
          </article>
        ))
      )}
    </div>
  );
}
