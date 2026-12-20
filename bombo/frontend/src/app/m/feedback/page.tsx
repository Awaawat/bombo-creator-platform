"use client";
import Link from "next/link";
import BaselinePanel from "./BaselinePanel";
import { FormEvent, useEffect, useState } from "react";
import {
  creatorApi,
  CreatorAccount,
  localDatetime,
  metricLabels,
  MetricKey,
} from "@/lib/creator-api";

type PositioningExperiment = {
  id: number;
  strategy_version: number;
  original_idea: string;
  objective: string;
  conflict_reason: string;
  created_at: string;
};
type Publication = {
  id: number;
  title: string;
  strategy_version: number | null;
  positioning_experiment_id: number | null;
  consultations: number;
  leads: number;
  orders: number;
  revenue: number;
  published_at: string;
  snapshot_time: string | null;
} & Record<MetricKey, number | null>;
type Snapshot = { id: number; snapshot_time: string } & Record<
  MetricKey,
  number | null
>;
type Summary = Record<string, number | string | null>;
const experimentLabel = (experiment: PositioningExperiment) =>
  `V${experiment.strategy_version} · ${experiment.original_idea} · ${experiment.objective} · ${experiment.conflict_reason} · ${new Date(experiment.created_at).toLocaleDateString("zh-CN")}`;
const blankMetrics = () =>
  Object.fromEntries(Object.keys(metricLabels).map((k) => [k, ""])) as Record<
    MetricKey,
    string
  >;
const input = "mt-1 w-full rounded-lg border border-gray-300 p-2 text-sm";
const button =
  "rounded-lg bg-violet-600 px-4 py-2 text-sm text-white disabled:opacity-50";
const format = (n: unknown) =>
  n === null || n === undefined
    ? "未采集"
    : Number(n).toLocaleString("zh-CN", { maximumFractionDigits: 4 });

function blankEvent(eventKey: string) {
  return {
    event_key: eventKey,
    event_type: "valid_lead",
    amount: "",
    publication_id: "",
    event_time: localDatetime(),
  };
}

export default function FeedbackPage() {
  const [accounts, setAccounts] = useState<CreatorAccount[]>([]);
  const [aid, setAid] = useState(0);
  const [publications, setPublications] = useState<Publication[]>([]);
  const [experiments, setExperiments] = useState<PositioningExperiment[]>([]);
  const [linkExperiment, setLinkExperiment] = useState<Record<number, string>>({});
  const [reviewWorthTrying, setReviewWorthTrying] = useState("");
  const [reviewChangePositioning, setReviewChangePositioning] = useState("");
  const [summary, setSummary] = useState<Summary | null>(null);
  const [notes, setNotes] = useState<string[]>([]);
  const [selected, setSelected] = useState(0);
  const [metrics, setMetrics] = useState(blankMetrics());
  const [observed, setObserved] = useState(localDatetime());
  const [snapshots, setSnapshots] = useState<Snapshot[]>([]);
  const [publication, setPublication] = useState({
    title: "",
    content_url: "",
    platform_content_id: "",
    positioning_experiment_id: null as number | null,
    published_at: localDatetime(),
    objective: "reach",
    topic_type: "",
    opening: "",
    cover: "",
  });
  const [event, setEvent] = useState(() => blankEvent(""));
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState("");
  const [refresh, setRefresh] = useState(0);
  useEffect(() => {
    setEvent((e) => ({ ...e, event_key: crypto.randomUUID() }));
    creatorApi<{ accounts: CreatorAccount[] }>("/accounts")
      .then((d) => {
        setAccounts(d.accounts);
        setAid(d.accounts[0]?.id || 0);
      })
      .catch((e) => setStatus(e.message));
  }, []);
  useEffect(() => {
    if (!aid) return;
    let active = true;
    setSummary(null);
    setNotes([]);
    setPublications([]);
    setExperiments([]);
    setLinkExperiment({});
    setReviewWorthTrying("");
    setReviewChangePositioning("");
    setSelected(0);
    setSnapshots([]);
    setMetrics(blankMetrics());
    setEvent((e) => ({ ...e, publication_id: "" }));
    Promise.all([
      creatorApi<{ publications: Publication[] }>(
        `/publications?account_id=${aid}`,
      ),
      creatorApi<{ summary: Summary; notes: string[] }>(
        `/feedback-summary?account_id=${aid}`,
      ),
      creatorApi<{ experiments: PositioningExperiment[] }>(
        `/accounts/${aid}/positioning-experiments`,
      ),
    ])
      .then(([p, s, e]) => {
        if (active) {
          setPublications(p.publications);
          setSummary(s.summary);
          setNotes(s.notes);
          setExperiments(e.experiments);
        }
      })
      .catch((e) => {
        if (active) setStatus(e.message);
      });
    return () => {
      active = false;
    };
  }, [aid, refresh]);
  async function run(action: () => Promise<void>) {
    setBusy(true);
    setStatus("");
    try {
      await action();
      setStatus("已保存。请核对数据和归因。");
      setRefresh((r) => r + 1);
    } catch (e) {
      setStatus((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  function savePublication(e: FormEvent) {
    e.preventDefault();
    void run(async () => {
      await creatorApi("/publications", {
        account_id: aid,
        title: publication.title,
        content_url: publication.content_url || null,
        platform_content_id: publication.platform_content_id || null,
        positioning_experiment_id: publication.positioning_experiment_id || null,
        published_at: new Date(publication.published_at).toISOString(),
        objective: publication.objective,
        content_features: {
          topic_type: publication.topic_type,
          opening: publication.opening,
          cover: publication.cover,
        },
      });
      setPublication({
        ...publication,
        title: "",
        content_url: "",
        platform_content_id: "",
        positioning_experiment_id: null,
      });
    });
  }
  async function linkPublication(publicationId: number) {
    const experimentId = Number(linkExperiment[publicationId]);
    if (!experimentId) return;
    setBusy(true);
    setStatus("");
    try {
      await creatorApi(`/publications/${publicationId}/positioning-experiment`, { experiment_id: experimentId });
      setPublications((items) => items.map((item) => item.id === publicationId
        ? { ...item, positioning_experiment_id: experimentId } : item));
      setStatus("已关联定位实验。关联不可覆盖或解除。");
      try {
        const result = await creatorApi<{ publications: Publication[] }>(
          `/publications?account_id=${aid}`,
        );
        setPublications(result.publications);
      } catch {
        setStatus("已关联定位实验，发布列表刷新失败。请稍后刷新页面核对。");
      }
    } catch (e) {
      setStatus((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  function saveMetrics(e: FormEvent) {
    e.preventDefault();
    void run(async () => {
      await creatorApi("/metrics", {
        publication_id: selected,
        snapshot_time: new Date(observed).toISOString(),
        ...Object.fromEntries(
          Object.entries(metrics).map(([k, v]) => [
            k,
            v === "" ? null : Number(v),
          ]),
        ),
      });
    });
  }
  function saveEvent(e: FormEvent) {
    e.preventDefault();
    void run(async () => {
      await creatorApi("/business-events", {
        account_id: aid,
        publication_id: event.publication_id
          ? Number(event.publication_id)
          : null,
        event_key: event.event_key,
        event_type: event.event_type,
        event_time: new Date(event.event_time).toISOString(),
        amount: event.amount || "0",
      });
      // 网络失败时保留 event_key，重试不重复记账。成功后才生成下一个事件标识。
      setEvent({
        ...event,
        event_key: crypto.randomUUID(),
        amount: "",
        event_time: localDatetime(),
      });
    });
  }
  const chosen = publications.find((p) => p.id === selected);
  useEffect(() => {
    if (!selected) return;
    let active = true;
    creatorApi<{ snapshots: Snapshot[] }>(`/publications/${selected}/metrics`)
      .then((data) => {
        if (active) setSnapshots(data.snapshots);
      })
      .catch((e) => {
        if (active) setStatus(e.message);
      });
    return () => {
      active = false;
    };
  }, [selected]);
  function selectPublication(id: number) {
    if (id === selected) return;
    setSelected(id);
    setMetrics(blankMetrics());
    setObserved(localDatetime());
    setSnapshots([]);
    setReviewWorthTrying("");
    setReviewChangePositioning("");
  }
  return (
    <div className="space-y-4 p-4 pb-20">
      <Link href="/m/profile" className="text-sm text-violet-700">
        返回我的
      </Link>
      <h1 className="text-xl font-bold">内容反馈复盘</h1>
      <p className="text-sm text-gray-600">
        当前为人工录入的累计数据台账，尚未连接平台后台、CRM 或 Pi
        Agent。流量、涨粉和经营事件分别记录。
      </p>
      {status && (
        <p
          role="status"
          className="rounded bg-violet-50 p-3 text-sm text-violet-800"
        >
          {status}
        </p>
      )}
      {accounts.length === 0 ? (
        <div className="rounded bg-white p-4">
          <Link href="/m/strategy" className="text-violet-700">
            先登记账号与价值定位
          </Link>
          <p>
            <Link href="/login">登录 BOMBO</Link>
          </p>
        </div>
      ) : (
        <>
          <label className="block text-sm">
            当前账号
            <select
              className={input}
              value={aid}
              disabled={busy}
              onChange={(e) => {
                setAid(Number(e.target.value));
                setEvent(blankEvent(crypto.randomUUID()));
                setStatus("");
                setPublication({
                  title: "",
                  content_url: "",
                  platform_content_id: "",
                  positioning_experiment_id: null,
                  published_at: localDatetime(),
                  objective: "reach",
                  topic_type: "",
                  opening: "",
                  cover: "",
                });
                setReviewWorthTrying("");
                setReviewChangePositioning("");
              }}
            >
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.display_name} · {a.platform}
                </option>
              ))}
            </select>
          </label>
          {summary && (
            <section className="grid grid-cols-2 gap-2" aria-label="累计统计">
              {Object.entries({
                views: "阅读（已采集）",
                followers_gained: "新增粉丝（已采集）",
                consultations: "咨询事件",
                leads: "有效线索事件",
                orders: "订单事件",
                revenue: "成交额减退款（元）",
                favorite_rate: "收藏率（%）",
                follow_rate: "阅读涨粉率（%）",
                lead_rate: "已归因线索事件/阅读（%）",
                unattributed_leads: "来源未知线索",
                unattributed_revenue: "来源未知净收入（元）",
              }).map(([key, label]) => (
                <div key={key} className="rounded-xl bg-white p-3">
                  <p className="text-xs text-gray-600">{label}</p>
                  <p className="mt-1 font-bold">{format(summary[key])}</p>
                </div>
              ))}
            </section>
          )}
          {summary && (
            <p className="text-xs text-gray-600">
              已采集阅读的笔记 {format(summary.measured_publications)} / 全部{" "}
              {format(summary.publication_count)}。列表最近 100
              篇，汇总含全部笔记。
            </p>
          )}
          <ul className="space-y-1 text-xs text-gray-600">
            {notes.map((n) => (
              <li key={n}>• {n}</li>
            ))}
          </ul>
          <form
            onSubmit={savePublication}
            className="space-y-3 rounded-xl bg-white p-4"
          >
            <h2 className="font-semibold">登记已发布笔记</h2>
            <label className="block text-sm">
              标题
              <input
                required
                maxLength={1000}
                className={input}
                value={publication.title}
                onChange={(e) =>
                  setPublication({ ...publication, title: e.target.value })
                }
              />
            </label>
            <label className="block text-sm">
              笔记链接（可选）
              <input
                type="url"
                className={input}
                value={publication.content_url}
                onChange={(e) =>
                  setPublication({
                    ...publication,
                    content_url: e.target.value,
                  })
                }
              />
            </label>
            <label className="block text-sm">
              平台笔记 ID（建议填写，用于防重）
              <input
                maxLength={128}
                className={input}
                value={publication.platform_content_id}
                onChange={(e) =>
                  setPublication({
                    ...publication,
                    platform_content_id: e.target.value,
                  })
                }
              />
            </label>
            <label className="block text-sm">
              实际发布时间（本地时间）
              <input
                required
                type="datetime-local"
                className={input}
                value={publication.published_at}
                onChange={(e) =>
                  setPublication({
                    ...publication,
                    published_at: e.target.value,
                  })
                }
              />
            </label>
            <label className="block text-sm">
              关联定位实验（可选）
              <select
                className={input}
                value={publication.positioning_experiment_id ?? ""}
                onChange={(e) => setPublication({ ...publication, positioning_experiment_id: e.target.value ? Number(e.target.value) : null })}
              >
                <option value="">不关联</option>
                {experiments.map((experiment) => (
                  <option key={experiment.id} value={experiment.id}>{experimentLabel(experiment)}</option>
                ))}
              </select>
            </label>
            <label className="block text-sm">
              主要目标
              <select
                className={input}
                value={publication.objective}
                onChange={(e) =>
                  setPublication({ ...publication, objective: e.target.value })
                }
              >
                <option value="reach">流量</option>
                <option value="followers">涨粉</option>
                <option value="leads">获客</option>
                <option value="revenue">成交</option>
              </select>
            </label>
            {(
              [
                ["topic_type", "选题类型"],
                ["opening", "正文开头结构"],
                ["cover", "封面方式"],
              ] as const
            ).map(([key, label]) => (
              <label key={key} className="block text-sm">
                {label}
                <input
                  className={input}
                  value={publication[key]}
                  onChange={(e) =>
                    setPublication({ ...publication, [key]: e.target.value })
                  }
                />
              </label>
            ))}
            <button disabled={busy} className={button}>
              保存发布记录
            </button>
          </form>
          <section className="space-y-2 rounded-xl bg-white p-4">
            <h2 className="font-semibold">笔记与快照</h2>
            <p className="text-xs text-gray-600">
              选择笔记查看发布后同期表现或录入快照。下列经营数据仅计已归因的累计记录。
            </p>
            <p className="text-xs text-gray-600">
              曝光次数不作为必需指标；线索和净收入为 0 仅表示已登记事件，没有观察快照时显示未采集。粉丝画像、取关、后续留存：未采集。
            </p>
            {publications.length === 0 && (
              <p className="text-sm text-gray-600">暂无发布记录</p>
            )}
            {publications.map((p) => (
              <div key={p.id} className="rounded border border-gray-200 p-3">
                <button
                  disabled={busy}
                  type="button"
                  aria-pressed={selected === p.id}
                  onClick={() => selectPublication(p.id)}
                  className="w-full text-left"
                >
                  <p className="text-sm font-medium">{p.title}</p>
                  <p className="text-xs text-gray-600">阅读 {format(p.views)} · 收藏 {format(p.favorites)} · 涨粉 {format(p.followers_gained)} · 定位 V{p.strategy_version ?? "未设置"}</p>
                  <p className="mt-1 text-xs text-gray-700">咨询 {format(p.consultations)} · 有效线索 {format(p.leads)} · 订单 {format(p.orders)} · 净收入 ¥{format(p.revenue)}</p>
                </button>
                {p.positioning_experiment_id ? (
                  <p className="mt-2 text-xs text-violet-700">已关联定位实验：{experimentLabel(experiments.find((experiment) => experiment.id === p.positioning_experiment_id) ?? { id: p.positioning_experiment_id, strategy_version: 0, original_idea: "未知实验", objective: "未知目标", conflict_reason: "未知原因", created_at: "" })} · 关联不可覆盖或解除</p>
                ) : experiments.length > 0 ? (
                  <div className="mt-2 flex gap-2">
                    <label className="sr-only" htmlFor={`link-experiment-${p.id}`}>为已发布内容关联定位实验</label>
                    <select id={`link-experiment-${p.id}`} className={input} value={linkExperiment[p.id] ?? ""} onChange={(e) => setLinkExperiment({ ...linkExperiment, [p.id]: e.target.value })}>
                      <option value="">选择定位实验</option>
                      {experiments.map((experiment) => <option key={experiment.id} value={experiment.id}>{experimentLabel(experiment)}</option>)}
                    </select>
                    <button type="button" disabled={busy || !linkExperiment[p.id]} className={button} onClick={() => void linkPublication(p.id)}>关联定位实验</button>
                  </div>
                ) : null}
              </div>
            ))}
          </section>
          {chosen && (
            <section className="space-y-3 rounded-xl bg-white p-4">
              <h2 className="font-semibold">人工复盘判断</h2>
              <p className="text-xs text-gray-600">仅本页临时填写，不会保存到服务器；不证明定位因果，也不会自动修改长期定位。</p>
              <label className="block text-sm">这篇是否值得再试？<select aria-label="这篇是否值得再试？" className={input} value={reviewWorthTrying} onChange={(e) => setReviewWorthTrying(e.target.value)}><option value="">请选择</option><option value="yes">值得再试</option><option value="no">暂不再试</option></select></label>
              <label className="block text-sm">是否建议修改长期定位？<select aria-label="是否建议修改长期定位？" className={input} value={reviewChangePositioning} onChange={(e) => setReviewChangePositioning(e.target.value)}><option value="">请选择</option><option value="yes">建议人工讨论</option><option value="no">暂不修改</option></select></label>
            </section>
          )}
          {chosen && (
            <BaselinePanel
              key={chosen.id}
              accountId={aid}
              publicationId={chosen.id}
              title={chosen.title}
            />
          )}
          {chosen && (
            <form
              onSubmit={saveMetrics}
              className="space-y-3 rounded-xl bg-white p-4"
            >
              <h2 className="font-semibold">录入累计指标</h2>
              <p className="text-xs text-gray-600">
                空白表示未知，零表示确认没有。每次填写同一时间点的完整累计数据，不同快照之间不相加。
              </p>
              <label className="block text-sm">
                数据观察时间
                <input
                  required
                  type="datetime-local"
                  value={observed}
                  onChange={(e) => setObserved(e.target.value)}
                  className={input}
                />
              </label>
              <div className="grid grid-cols-2 gap-3">
                {Object.entries(metricLabels).map(([key, label]) => (
                  <label className="text-sm" key={key}>
                    {label}
                    <input
                      type="number"
                      min="0"
                      step="1"
                      placeholder="未知留空"
                      value={metrics[key as MetricKey]}
                      onChange={(e) =>
                        setMetrics({ ...metrics, [key]: e.target.value })
                      }
                      className={input}
                    />
                  </label>
                ))}
              </div>
              <button disabled={busy} className={button}>
                保存快照
              </button>
              {snapshots.map((s) => (
                <div key={s.id} className="border-t pt-2 text-xs text-gray-600">
                  {new Date(s.snapshot_time).toLocaleString()} · 阅读{" "}
                  {format(s.views)} · 收藏 {format(s.favorites)} · 涨粉{" "}
                  {format(s.followers_gained)}
                </div>
              ))}
            </form>
          )}
          <form
            onSubmit={saveEvent}
            className="space-y-3 rounded-xl bg-white p-4"
          >
            <h2 className="font-semibold">登记一条经营事件</h2>
            <p className="text-xs text-gray-600">
              一条代表一次事件，尚未按客户去重。只有确认来源后才关联笔记。金额以人民币记录，退款单独登记。
            </p>
            <label className="block text-sm">
              事件类型
              <select
                className={input}
                value={event.event_type}
                onChange={(e) =>
                  setEvent({ ...event, event_type: e.target.value, amount: "" })
                }
              >
                <option value="consultation">咨询</option>
                <option value="valid_lead">有效线索</option>
                <option value="order">订单</option>
                <option value="refund">退款</option>
              </select>
            </label>
            <label className="block text-sm">
              事件发生时间
              <input
                required
                type="datetime-local"
                className={input}
                value={event.event_time}
                onChange={(e) =>
                  setEvent({ ...event, event_time: e.target.value })
                }
              />
            </label>
            <label className="block text-sm">
              来源笔记
              <select
                className={input}
                value={event.publication_id}
                onChange={(e) =>
                  setEvent({ ...event, publication_id: e.target.value })
                }
              >
                <option value="">来源未知，记到账号</option>
                {publications.map((p) => (
                  <option value={p.id} key={p.id}>
                    {p.title}
                  </option>
                ))}
              </select>
            </label>
            {(event.event_type === "order" ||
              event.event_type === "refund") && (
              <label className="block text-sm">
                金额（元）
                <input
                  type="number"
                  min="0"
                  max="999999999999.99"
                  step="0.01"
                  required
                  className={input}
                  value={event.amount}
                  onChange={(e) =>
                    setEvent({ ...event, amount: e.target.value })
                  }
                />
              </label>
            )}
            <button disabled={busy || !event.event_key} className={button}>
              保存经营事件
            </button>
          </form>
        </>
      )}
    </div>
  );
}
