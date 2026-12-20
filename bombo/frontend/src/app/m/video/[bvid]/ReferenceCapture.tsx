"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { creatorApi, CreatorAccount } from "@/lib/creator-api";

type Intent = "inspiration" | "research" | "avoid";
type Pos = "topic" | "title" | "cover" | "structure" | "tone" | "audience";
type Neg =
  | "clickbait"
  | "advertising"
  | "off_brand"
  | "visual_noise"
  | "low_density"
  | "unreliable";
const positives: [Pos, string][] = [
  ["topic", "选题"],
  ["title", "标题"],
  ["cover", "封面"],
  ["structure", "结构"],
  ["tone", "语气"],
  ["audience", "目标人群"],
];
const negatives: [Neg, string][] = [
  ["clickbait", "标题夸张"],
  ["advertising", "广告感强"],
  ["off_brand", "不符合账号定位"],
  ["visual_noise", "画面杂乱"],
  ["low_density", "信息密度低"],
  ["unreliable", "内容不可信"],
];

export default function ReferenceCapture({ bvid }: { bvid: string }) {
  const [accounts, setAccounts] = useState<CreatorAccount[]>([]);
  const [aid, setAid] = useState(0);
  const [saved, setSaved] = useState(false);
  const [loading, setLoading] = useState(false);
  const [intent, setIntent] = useState<Intent>("inspiration");
  const [positive, setPositive] = useState<Pos[]>([]);
  const [negative, setNegative] = useState<Neg[]>([]);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("");

  useEffect(() => {
    let active = true;
    creatorApi<{ accounts: CreatorAccount[] }>("/accounts")
      .then(async (data) => {
        if (!active) return;
        setAccounts(data.accounts);
        const account = data.accounts.find(
          (item) => item.platform === "bilibili",
        );
        setAid(account?.id || 0);
      })
      .catch((error) => {
        if (active) setStatus(error.message);
      });
    return () => {
      active = false;
    };
  }, []);

  useEffect(() => {
    if (!aid) {
      setLoading(false);
      setSaved(false);
      setPositive([]);
      setNegative([]);
      setNote("");
      return;
    }
    let active = true;
    setLoading(true);
    setSaved(false);
    setIntent("inspiration");
    setPositive([]);
    setNegative([]);
    setNote("");
    setStatus("");
    creatorApi<{
      reference: {
        preferences: {
          intent: Intent;
          positive: Pos[];
          negative: Neg[];
          note: string;
        };
      } | null;
    }>(`/references/${encodeURIComponent(bvid)}?account_id=${aid}`)
      .then((data) => {
        if (!active) return;
        const record = data.reference;
        setSaved(Boolean(record));
        setIntent(record?.preferences.intent || "inspiration");
        setPositive(record?.preferences.positive || []);
        setNegative(record?.preferences.negative || []);
        setNote(record?.preferences.note || "");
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
  }, [aid, bvid]);

  const toggle = <T extends string>(
    items: T[],
    value: T,
    setter: (next: T[]) => void,
  ) =>
    setter(
      items.includes(value)
        ? items.filter((item) => item !== value)
        : [...items, value],
    );
  async function save() {
    if (!aid) return;
    if (intent === "avoid" && !negative.length && !note.trim()) {
      setStatus("标记为避开时，请选择原因或填写说明。");
      return;
    }
    setBusy(true);
    setStatus("");
    try {
      await creatorApi("/references", {
        account_id: aid,
        source_id: bvid,
        preferences: { intent, positive, negative, note: note.trim() },
      });
      setSaved(true);
      setStatus("参考卡已保存到当前账号。");
    } catch (error) {
      setStatus((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function remove() {
    setBusy(true);
    setStatus("");
    try {
      const { reference } = await creatorApi<{
        reference: { id: number } | null;
      }>(`/references/${encodeURIComponent(bvid)}?account_id=${aid}`);
      if (reference)
        await creatorApi(`/references/${reference.id}`, undefined, "DELETE");
      setSaved(false);
      setPositive([]);
      setNegative([]);
      setNote("");
      setIntent("inspiration");
      setStatus("已从当前账号的参考库移除。");
    } catch (error) {
      setStatus((error as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const bilibiliAccounts = accounts.filter(
    (account) => account.platform === "bilibili",
  );
  const chip = "rounded-full border px-3 py-2 text-xs";
  return (
    <section
      className="mt-4 space-y-3 rounded-xl bg-white p-4 shadow-sm"
      aria-label="参考内容标记"
    >
      <div>
        <h2 className="font-semibold text-gray-800">保存为账号参考</h2>
        <p className="mt-1 text-xs text-gray-500">
          保存视频信息与当前 AI 分析摘要快照。不同账号分别标记。
        </p>
      </div>
      {bilibiliAccounts.length === 0 ? (
        <Link className="text-sm text-violet-700" href="/m/strategy">
          先登记一个 B 站创作账号
        </Link>
      ) : (
        <>
          <label className="block text-xs">
            参考库账号
            <select
              aria-label="参考库账号"
              className="mt-1 w-full rounded-lg border p-2"
              value={aid}
              disabled={busy || loading}
              onChange={(e) => setAid(Number(e.target.value))}
            >
              {bilibiliAccounts.map((account) => (
                <option key={account.id} value={account.id}>
                  {account.display_name} · {account.platform}
                </option>
              ))}
            </select>
          </label>
          <fieldset className="flex flex-wrap gap-2">
            <legend className="mb-2 text-xs text-gray-600">
              这条内容的用途
            </legend>
            {(
              [
                ["inspiration", "喜欢，找灵感"],
                ["research", "仅供研究"],
                ["avoid", "不适合，避开"],
              ] as [Intent, string][]
            ).map(([value, label]) => (
              <button
                key={value}
                type="button"
                aria-pressed={intent === value}
                onClick={() => setIntent(value)}
                className={`${chip} ${intent === value ? "border-violet-600 bg-violet-50 text-violet-800" : "border-gray-200"}`}
              >
                {label}
              </button>
            ))}
          </fieldset>
          <fieldset>
            <legend className="mb-2 text-xs text-gray-600">
              想借鉴哪些部分
            </legend>
            <div className="flex flex-wrap gap-2">
              {positives.map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  aria-pressed={positive.includes(value)}
                  onClick={() => toggle(positive, value, setPositive)}
                  className={`${chip} ${positive.includes(value) ? "border-emerald-600 bg-emerald-50 text-emerald-800" : "border-gray-200"}`}
                >
                  {label}
                </button>
              ))}
            </div>
          </fieldset>
          <fieldset>
            <legend className="mb-2 text-xs text-gray-600">
              需要避免的问题
            </legend>
            <div className="flex flex-wrap gap-2">
              {negatives.map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  aria-pressed={negative.includes(value)}
                  onClick={() => toggle(negative, value, setNegative)}
                  className={`${chip} ${negative.includes(value) ? "border-rose-600 bg-rose-50 text-rose-800" : "border-gray-200"}`}
                >
                  {label}
                </button>
              ))}
            </div>
          </fieldset>
          <label className="block text-xs">
            补充说明
            <textarea
              aria-label="补充说明"
              maxLength={1000}
              rows={2}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              className="mt-1 w-full rounded-lg border p-2 text-sm"
              placeholder="例如：只参考清单结构，账号人设不匹配"
            />
          </label>
          <div className="flex gap-2">
            <button
              type="button"
              disabled={busy || loading || !aid}
              onClick={() => void save()}
              className="rounded-lg bg-violet-600 px-4 py-2 text-sm text-white disabled:opacity-50"
            >
              {busy ? "保存中…" : saved ? "更新参考标记" : "保存参考卡"}
            </button>
            {saved && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void remove()}
                className="rounded-lg border px-4 py-2 text-sm disabled:opacity-50"
              >
                移除
              </button>
            )}
          </div>
        </>
      )}
      {status && (
        <p role="status" className="text-xs text-violet-800">
          {status}
        </p>
      )}
    </section>
  );
}
