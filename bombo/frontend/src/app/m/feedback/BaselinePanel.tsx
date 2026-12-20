import { useEffect, useState } from "react";
import { creatorApi } from "@/lib/creator-api";

const labels = {
  views: "阅读",
  followers_gained: "涨粉",
  follow_rate: "涨粉率 (%)",
  favorite_rate: "收藏率 (%)",
  interaction_rate: "互动率 (%)",
  leads: "有效线索记录",
  revenue: "净收入 (元)",
};
type Key = keyof typeof labels;
type Baseline = {
  current:
    (Record<Key, number | null> & { snapshot_time: string | null }) | null;
  metrics: Record<Key, { median: number | null; count: number }>;
  min_samples: number;
  prior_count: number;
};
const periods = [
  [24, "24 小时"],
  [72, "72 小时"],
  [168, "7 天"],
] as const;
const display = (value: number | null) =>
  value == null
    ? "未采集"
    : Number(value).toLocaleString("zh-CN", { maximumFractionDigits: 4 });

export default function BaselinePanel({
  accountId,
  publicationId,
  title,
}: {
  accountId: number;
  publicationId: number;
  title: string;
}) {
  const [hours, setHours] = useState(24);
  const [result, setResult] = useState<Baseline | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setResult(null);
    setError("");
    creatorApi<Baseline>(
      `/accounts/${accountId}/baseline?publication_id=${publicationId}&hours=${hours}`,
    )
      .then((data) => {
        if (active) setResult(data);
      })
      .catch((e) => {
        if (active) setError(e.message);
      });
    return () => {
      active = false;
    };
  }, [accountId, publicationId, hours]);
  return (
    <section
      className="space-y-3 rounded-xl bg-white p-4 text-sm"
      aria-label="单篇复盘"
    >
      <h2 className="break-words font-semibold">单篇复盘 · {title}</h2>
      <div className="flex items-center gap-1 text-xs">
        发布后
        {periods.map(([value, label]) => (
          <button
            key={value}
            type="button"
            aria-pressed={hours === value}
            onClick={() => {
              if (hours !== value) {
                setResult(null);
                setHours(value);
              }
            }}
            className={`rounded-full px-3 py-2 ${hours === value ? "bg-violet-600 text-white" : "bg-gray-100"}`}
          >
            {label}
          </button>
        ))}
      </div>
      {error && <p role="alert">{error}</p>}
      {!result && !error && <p>正在加载对比数据…</p>}
      {result && (
        <>
          {!result.current ? (
            <p>这篇笔记还没到观察时间，先查看历史表现。</p>
          ) : (
            <p className="text-xs text-gray-600">
              {result.current.snapshot_time
                ? `本篇快照取自 ${new Date(result.current.snapshot_time).toLocaleString()}`
                : "本篇在观察期最后 10% 的时间内没有快照，可在下方补录。"}
            </p>
          )}
          <table className="w-full table-fixed text-right text-xs tabular-nums [overflow-wrap:anywhere]">
            <thead className="text-gray-500">
              <tr>
                <th className="w-[30%] py-2 text-left">指标</th>
                <th>本篇</th>
                <th>历史中位数</th>
                <th className="w-[15%]">样本</th>
              </tr>
            </thead>
            <tbody>
              {(Object.keys(labels) as Key[]).map((key) => {
                const metric = result.metrics[key];
                return (
                  <tr key={key} className="border-t border-gray-100">
                    <th className="py-2 text-left font-normal">
                      {labels[key]}
                    </th>
                    <td className="font-semibold text-violet-800">
                      {result.current ? display(result.current[key]) : "—"}
                    </td>
                    <td>
                      {metric.median == null
                        ? "样本不足"
                        : display(metric.median)}
                    </td>
                    <td>{metric.count}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          <p className="text-xs leading-relaxed text-gray-600">
            对照同账号此前最近 30 篇中已到观察时间的笔记，本次纳入{" "}
            {result.prior_count} 篇。每项至少 {result.min_samples}{" "}
            个样本才显示中位数。流量指标取观察期最后 10%
            内的最新快照。互动率为赞、藏、评、分享合计除以阅读。
          </p>
          <p className="text-xs text-gray-600">
            线索和净收入统计整个观察期内归到该篇的记录，未登记按 0
            计，实际结果可能更高或更低。
          </p>
        </>
      )}
    </section>
  );
}
