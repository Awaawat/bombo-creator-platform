"use client";
import Link from "next/link";
import { FormEvent, useEffect, useState } from "react";
import { creatorApi, CreatorAccount } from "@/lib/creator-api";

type Value = {
  name: string;
  priority: "primary" | "secondary";
  locked: boolean;
};
type Strategy = {
  strategy_version: number;
  identity: string;
  target_audience: string[];
  core_values: Value[];
  value_carriers: string[];
  content_directions: string[];
  business_objectives: string[];
  tone: string;
  visual_style: string;
  hard_constraints: string[];
  forbidden_patterns: string[];
};
const empty: Strategy = {
  strategy_version: 0,
  identity: "",
  target_audience: [],
  core_values: [],
  value_carriers: [],
  content_directions: [],
  business_objectives: [],
  tone: "",
  visual_style: "",
  hard_constraints: [],
  forbidden_patterns: [],
};
const lists = {
  target_audience: "目标人群",
  value_carriers: "价值载体，如真实项目、人物配音",
  content_directions: "内容方向，如健身教程、AI 编程",
  business_objectives: "经营目标，如涨粉、有效获客",
  hard_constraints: "长期约束，如不虚构体验",
  forbidden_patterns: "禁用表达或方向",
};
const input = "w-full rounded-lg border border-gray-300 p-2 text-sm";

export default function StrategyPage() {
  const [accounts, setAccounts] = useState<CreatorAccount[]>([]);
  const [selected, setSelected] = useState(0);
  const [strategy, setStrategy] = useState<Strategy>(empty);
  const [status, setStatus] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [newAccount, setNewAccount] = useState({
    display_name: "",
    platform_account_id: "",
    platform: "xiaohongshu",
  });
  const [history, setHistory] = useState<
    { strategy_version: number; strategy: Strategy }[]
  >([]);
  useEffect(() => {
    creatorApi<{ accounts: CreatorAccount[] }>("/accounts")
      .then((d) => {
        setAccounts(d.accounts);
        setSelected(d.accounts[0]?.id || 0);
      })
      .catch((e) => setStatus(e.message))
      .finally(() => setLoading(false));
  }, []);
  useEffect(() => {
    if (!selected) return;
    let active = true;
    setLoading(true);
    setStatus("");
    setHistory([]);
    creatorApi<{ strategy: Partial<Strategy> }>(
      `/accounts/${selected}/strategy`,
    )
      .then((d) => {
        if (active) setStrategy({ ...empty, ...d.strategy });
      })
      .catch((e) => {
        if (active) setStatus(e.message);
      })
      .finally(() => {
        if (active) setLoading(false);
      });
    return () => {
      active = false;
    };
  }, [selected]);
  async function create(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setStatus("");
    try {
      const d = await creatorApi<{ account: CreatorAccount }>(
        "/accounts",
        newAccount,
      );
      setAccounts([...accounts, d.account]);
      setSelected(d.account.id);
      setNewAccount({
        display_name: "",
        platform_account_id: "",
        platform: "xiaohongshu",
      });
    } catch (e) {
      setStatus((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function save(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setStatus("");
    try {
      const { strategy_version, ...fields } = strategy;
      const d = await creatorApi<{ strategy: Strategy }>(
        `/accounts/${selected}/strategy`,
        { ...fields, expected_version: strategy_version },
        "PUT",
      );
      setStrategy(d.strategy);
      setStatus(
        `已保存 V${d.strategy.strategy_version}，原策略已保留在历史记录中。`,
      );
    } catch (e) {
      setStatus((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function showHistory() {
    try {
      setHistory(
        (
          await creatorApi<{ versions: typeof history }>(
            `/accounts/${selected}/strategy-history`,
          )
        ).versions,
      );
    } catch (e) {
      setStatus((e as Error).message);
    }
  }
  return (
    <div className="space-y-4 p-4 pb-20">
      <Link href="/m/profile" className="text-sm text-violet-700">
        返回我的
      </Link>
      <h1 className="text-xl font-bold">账号价值定位</h1>
      <p className="text-sm text-gray-600">
        登记创作账号仅保存定位信息，尚未授权或同步平台后台。核心价值作为后续
        Agent 的长期约束。
      </p>
      {status && (
        <p
          role="status"
          className="rounded bg-violet-50 p-3 text-sm text-violet-800"
        >
          {status}
        </p>
      )}
      <Link href="/login" className="text-sm text-violet-700">
        登录 BOMBO
      </Link>
      <form onSubmit={create} className="space-y-2 rounded-xl bg-white p-4">
        <h2 className="font-medium">登记账号</h2>
        <label className="block text-sm">
          账号名称
          <input
            required
            maxLength={128}
            className={input}
            value={newAccount.display_name}
            onChange={(e) =>
              setNewAccount({ ...newAccount, display_name: e.target.value })
            }
          />
        </label>
        <label className="block text-sm">
          平台账号标识
          <input
            required
            maxLength={128}
            placeholder="填写自己的平台账号 ID，便于区分账号"
            className={input}
            value={newAccount.platform_account_id}
            onChange={(e) =>
              setNewAccount({
                ...newAccount,
                platform_account_id: e.target.value,
              })
            }
          />
        </label>
        <label className="block text-sm">
          平台
          <select
            className={input}
            value={newAccount.platform}
            onChange={(e) =>
              setNewAccount({ ...newAccount, platform: e.target.value })
            }
          >
            <option value="xiaohongshu">小红书</option>
            <option value="bilibili">B站</option>
          </select>
        </label>
        <button
          disabled={busy}
          className="rounded bg-violet-600 px-4 py-2 text-white disabled:opacity-50"
        >
          登记账号
        </button>
      </form>
      {accounts.length > 0 && (
        <>
          <label className="block text-sm">
            当前账号
            <select
              disabled={busy}
              className={input}
              value={selected}
              onChange={(e) => setSelected(Number(e.target.value))}
            >
              {accounts.map((a) => (
                <option key={a.id} value={a.id}>
                  {a.display_name} · {a.platform}
                </option>
              ))}
            </select>
          </label>
          {loading ? (
            <p>正在读取策略…</p>
          ) : (
            <form onSubmit={save} className="space-y-4 rounded-xl bg-white p-4">
              <h2 className="font-medium">
                长期策略 · V{strategy.strategy_version}
              </h2>
              <label className="block text-sm">
                账号身份
                <textarea
                  maxLength={1000}
                  className={input}
                  value={strategy.identity}
                  onChange={(e) =>
                    setStrategy({ ...strategy, identity: e.target.value })
                  }
                />
              </label>
              <fieldset className="space-y-2">
                <legend className="text-sm">核心价值与优先级</legend>
                <p className="text-xs text-gray-500">
                  锁定表示后续 Agent
                  只能提出调整建议。创作者可以自行编辑，保存后产生新版本。
                </p>
                {strategy.core_values.map((v, i) => (
                  <div className="flex flex-wrap gap-2" key={i}>
                    <input
                      required
                      maxLength={100}
                      aria-label={`价值 ${i + 1}`}
                      placeholder="如实用价值、娱乐价值"
                      className={`${input} flex-1 min-w-32`}
                      value={v.name}
                      onChange={(e) =>
                        setStrategy({
                          ...strategy,
                          core_values: strategy.core_values.map((x, n) =>
                            n === i ? { ...x, name: e.target.value } : x,
                          ),
                        })
                      }
                    />
                    <select
                      aria-label="价值优先级"
                      value={v.priority}
                      onChange={(e) =>
                        setStrategy({
                          ...strategy,
                          core_values: strategy.core_values.map((x, n) =>
                            n === i
                              ? {
                                  ...x,
                                  priority: e.target.value as Value["priority"],
                                }
                              : x,
                          ),
                        })
                      }
                    >
                      <option value="primary">主要</option>
                      <option value="secondary">次要</option>
                    </select>
                    <label className="text-sm">
                      <input
                        type="checkbox"
                        checked={v.locked}
                        onChange={(e) =>
                          setStrategy({
                            ...strategy,
                            core_values: strategy.core_values.map((x, n) =>
                              n === i ? { ...x, locked: e.target.checked } : x,
                            ),
                          })
                        }
                      />
                      锁定
                    </label>
                    <button
                      type="button"
                      className="text-sm text-red-700"
                      onClick={() =>
                        setStrategy({
                          ...strategy,
                          core_values: strategy.core_values.filter(
                            (_, n) => n !== i,
                          ),
                        })
                      }
                    >
                      移除
                    </button>
                  </div>
                ))}
                <button
                  type="button"
                  disabled={strategy.core_values.length >= 10}
                  className="text-sm text-violet-700"
                  onClick={() =>
                    setStrategy({
                      ...strategy,
                      core_values: [
                        ...strategy.core_values,
                        { name: "", priority: "primary", locked: true },
                      ],
                    })
                  }
                >
                  添加价值
                </button>
              </fieldset>
              {Object.entries(lists).map(([key, label]) => (
                <label key={key} className="block text-sm">
                  {label}（每行一项）
                  <textarea
                    rows={3}
                    className={input}
                    value={strategy[key as keyof typeof lists].join("\n")}
                    onChange={(e) =>
                      setStrategy({
                        ...strategy,
                        [key]: e.target.value.split("\n"),
                      })
                    }
                  />
                </label>
              ))}
              <label className="block text-sm">
                表达语气
                <textarea
                  className={input}
                  value={strategy.tone}
                  onChange={(e) =>
                    setStrategy({ ...strategy, tone: e.target.value })
                  }
                />
              </label>
              <label className="block text-sm">
                视觉风格
                <textarea
                  className={input}
                  value={strategy.visual_style}
                  onChange={(e) =>
                    setStrategy({ ...strategy, visual_style: e.target.value })
                  }
                />
              </label>
              <button
                disabled={busy}
                className="rounded bg-violet-600 px-4 py-2 text-white disabled:opacity-50"
              >
                {busy ? "保存中…" : "保存策略新版本"}
              </button>
              <button
                type="button"
                className="ml-3 text-sm text-violet-700"
                onClick={showHistory}
              >
                查看历史版本
              </button>
            </form>
          )}
          {history.map((v) => (
            <details key={v.strategy_version} className="rounded bg-white p-3">
              <summary>
                策略 V{v.strategy_version} · {v.strategy.identity}
              </summary>
              <pre className="overflow-auto whitespace-pre-wrap text-xs">
                {JSON.stringify(v.strategy, null, 2)}
              </pre>
            </details>
          ))}
        </>
      )}
    </div>
  );
}
