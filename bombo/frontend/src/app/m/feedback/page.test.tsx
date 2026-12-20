import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import FeedbackPage from "./page";
import { creatorApi } from "@/lib/creator-api";

jest.mock("@/lib/creator-api", () => ({
  creatorApi: jest.fn(),
  localDatetime: () => "2025-01-01T00:00",
  metricLabels: jest.requireActual("@/lib/creator-api").metricLabels,
}));
function baseline(value: number | null) {
  const keys = ["views", "followers_gained", "follow_rate", "favorite_rate", "interaction_rate", "leads", "revenue"];
  return {
    current: { snapshot_time: value === null ? null : "2025-01-02T00:00:00Z", leads: value, revenue: value },
    metrics: Object.fromEntries(keys.map(key => [key, { count: 2, median: null }])),
    prior_count: 2, min_samples: 3,
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>(done => { resolve = done; });
  return { promise, resolve };
}

const api = creatorApi as jest.Mock;
const account = { id: 1, display_name: "定位账号", platform: "xiaohongshu", platform_account_id: "x" };
const account2 = { id: 2, display_name: "第二账号", platform: "bilibili", platform_account_id: "y" };
const experiment = { id: 11, strategy_version: 2, original_idea: "跨界想法", objective: "followers", conflict_reason: "会改变定位", created_at: "2025-01-01T00:00:00Z" };
const publication = { id: 21, title: "已发布内容", strategy_version: 2, positioning_experiment_id: null, consultations: 0, leads: 0, orders: 0, revenue: 0, published_at: "2025-01-01T00:00:00Z", snapshot_time: null, views: null, likes: null, favorites: null, comments: null, shares: null, followers_gained: null, impressions: null, profile_visits: null };

beforeEach(() => {
  api.mockReset();
  api.mockImplementation((path: string) => {
    if (path === "/accounts") return Promise.resolve({ accounts: [account, account2] });
    if (path === "/accounts/1/positioning-experiments") return Promise.resolve({ experiments: [experiment] });
    if (path === "/accounts/2/positioning-experiments") return Promise.resolve({ experiments: [] });
    if (path.startsWith("/publications?account_id=1")) return Promise.resolve({ publications: [publication] });
    if (path.startsWith("/publications?account_id=2")) return Promise.resolve({ publications: [] });
    if (path.startsWith("/feedback-summary")) return Promise.resolve({ summary: {}, notes: [] });
    if (path.includes("/metrics")) return Promise.resolve({ snapshots: [] });
    if (path.includes("/baseline?")) return Promise.resolve(baseline(null));
    return Promise.resolve({ publication: { ...publication, positioning_experiment_id: 11 } });
  });
});

test("offers current-account experiment when creating a publication", async () => {
  render(<FeedbackPage />);
  expect(await screen.findByLabelText("关联定位实验（可选）")).toBeInTheDocument();
  const experimentSelect = screen.getByLabelText("关联定位实验（可选）");
  expect(await screen.findAllByRole("option", { name: /跨界想法.*2025/ })).toHaveLength(2);
  fireEvent.change(experimentSelect, { target: { value: "11" } });
  fireEvent.change(screen.getByLabelText("标题"), { target: { value: "新内容" } });
  fireEvent.click(screen.getByRole("button", { name: "保存发布记录" }));
  await waitFor(() => {
    const call = api.mock.calls.find(([path]: [string]) => path === "/publications");
    expect(call?.[1]).toEqual(expect.objectContaining({ positioning_experiment_id: 11 }));
  });
  expect(experimentSelect).toHaveValue("");
});

test("links an existing unlinked publication and does not offer rebinding after success", async () => {
  const listedPublication = { ...publication, title: "刷新后的标题", positioning_experiment_id: 11 };
  let listCalls = 0;
  const normal = api.getMockImplementation()!;
  api.mockImplementation((path: string, body?: unknown) => {
    if (path.startsWith("/publications?account_id=1")) {
      listCalls += 1;
      return Promise.resolve({ publications: listCalls === 1 ? [publication] : [listedPublication] });
    }
    return normal(path, body);
  });
  render(<FeedbackPage />);
  const linkSelect = await screen.findByLabelText("为已发布内容关联定位实验");
  fireEvent.change(linkSelect, { target: { value: "11" } });
  fireEvent.click(screen.getByRole("button", { name: "关联定位实验" }));
  await waitFor(() => expect(api).toHaveBeenCalledWith("/publications/21/positioning-experiment", { experiment_id: 11 }));
  expect(await screen.findByRole("button", { name: /刷新后的标题/ })).toBeInTheDocument();
  expect(screen.getByText(/已关联定位实验：.*跨界想法.*会改变定位/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "关联定位实验" })).not.toBeInTheDocument();
});

test("a failed list refresh keeps the confirmed link and the current review", async () => {
  const normal = api.getMockImplementation()!;
  let linked = false;
  api.mockImplementation((path: string, body?: unknown) => {
    if (path === "/publications/21/positioning-experiment") linked = true;
    if (linked && path === "/publications?account_id=1") return Promise.reject(new Error("读取失败"));
    return normal(path, body);
  });
  render(<FeedbackPage />);
  fireEvent.click(await screen.findByRole("button", { name: /已发布内容/ }));
  await screen.findByRole("table");
  fireEvent.change(screen.getByLabelText("这篇是否值得再试？"), { target: { value: "yes" } });
  fireEvent.change(screen.getByLabelText("为已发布内容关联定位实验"), { target: { value: "11" } });
  fireEvent.click(screen.getByRole("button", { name: "关联定位实验" }));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent(/已关联.*刷新失败/));
  expect(screen.getByLabelText("这篇是否值得再试？")).toHaveValue("yes");
  expect(screen.getByText(/已关联定位实验：.*跨界想法/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "关联定位实验" })).not.toBeInTheDocument();
});

test("keeps the two temporary review questions separate and states they are not persisted", async () => {
  render(<FeedbackPage />);
  const titles = await screen.findAllByText("已发布内容");
  fireEvent.click(titles[0]);
  await screen.findByRole("table");
  expect(screen.getByText(/不证明定位因果/)).toBeInTheDocument();
  expect(screen.getByLabelText("这篇是否值得再试？")).toBeInTheDocument();
  expect(screen.getByLabelText("是否建议修改长期定位？")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("这篇是否值得再试？"), { target: { value: "yes" } });
  fireEvent.change(screen.getByLabelText("是否建议修改长期定位？"), { target: { value: "no" } });
  expect(api.mock.calls.some(([path]: [string]) => path.includes("review"))).toBe(false);
});

test("changing publication clears both temporary judgments", async () => {
  const normal = api.getMockImplementation()!;
  api.mockImplementation(path => path.startsWith("/publications?")
    ? Promise.resolve({ publications: [publication, { ...publication, id: 22, title: "第二篇" }] }) : normal(path));
  render(<FeedbackPage />);
  fireEvent.click(await screen.findByRole("button", { name: /已发布内容/ }));
  await screen.findByRole("table");
  fireEvent.change(screen.getByLabelText("这篇是否值得再试？"), { target: { value: "yes" } });
  fireEvent.change(screen.getByLabelText("是否建议修改长期定位？"), { target: { value: "no" } });
  fireEvent.click(screen.getByRole("button", { name: /第二篇/ }));
  await screen.findByRole("table");
  expect(screen.getByLabelText("关联定位实验（可选）")).toHaveValue("");
  expect(screen.getByLabelText("这篇是否值得再试？")).toHaveValue("");
  expect(screen.getByLabelText("是否建议修改长期定位？")).toHaveValue("");
});

test("24/72/168 hour review ignores a late window and distinguishes missing from recorded zero", async () => {
  const slow = deferred<ReturnType<typeof baseline>>();
  const normal = api.getMockImplementation()!;
  const prefix = "/accounts/1/baseline?publication_id=21&hours=";
  api.mockImplementation(path => path === prefix + 24 ? slow.promise : path === prefix + 72 ? Promise.resolve(baseline(0)) : normal(path));
  render(<FeedbackPage />);
  fireEvent.click(await screen.findByRole("button", { name: /已发布内容/ }));
  expect(api).toHaveBeenCalledWith(prefix + 24);
  fireEvent.click(screen.getByRole("button", { name: "72 小时" }));
  await screen.findByRole("table");
  await act(async () => { slow.resolve(baseline(99)); });
  const current = (name: RegExp) => within(screen.getByRole("row", { name })).getAllByRole("cell")[0];
  expect(current(/有效线索记录/)).toHaveTextContent(/^0$/);
  expect(current(/净收入/)).toHaveTextContent(/^0$/);
  fireEvent.click(screen.getByRole("button", { name: "7 天" }));
  await screen.findByRole("table");
  expect(api).toHaveBeenCalledWith(prefix + 168);
  expect(current(/有效线索记录/)).toHaveTextContent("未采集");
  expect(current(/净收入/)).toHaveTextContent("未采集");
});

test("old publications and experiments arriving after switching accounts stay hidden", async () => {
  const oldList = deferred<{ publications: typeof publication[] }>();
  const oldExperiments = deferred<{ experiments: typeof experiment[] }>();
  const normal = api.getMockImplementation()!;
  api.mockImplementation(path => {
    if (path === "/accounts/1/positioning-experiments") return oldExperiments.promise;
    if (path === "/publications?account_id=1") return oldList.promise;
    if (path === "/publications?account_id=2") return Promise.resolve({ publications: [{ ...publication, id: 42, title: "新账号文章" }] });
    return normal(path);
  });
  render(<FeedbackPage />);
  await waitFor(() => expect(api).toHaveBeenCalledWith("/accounts/1/positioning-experiments"));
  fireEvent.change(screen.getByLabelText("当前账号"), { target: { value: "2" } });
  await screen.findByRole("button", { name: /新账号文章/ });
  await act(async () => { oldList.resolve({ publications: [publication] }); oldExperiments.resolve({ experiments: [experiment] }); });
  expect(screen.getByRole("button", { name: /新账号文章/ })).toBeInTheDocument();
  expect(screen.queryAllByText(/已发布内容|跨界想法/)).toHaveLength(0);
});

test.each(["order", "refund"])("keeps the %s key on retry but clears the whole draft when switching accounts", async (eventType) => {
  const uuid = jest.spyOn(crypto, "randomUUID")
    .mockReturnValueOnce("00000000-0000-4000-8000-000000000001")
    .mockReturnValue("00000000-0000-4000-8000-000000000002");
  const normal = api.getMockImplementation()!;
  const submitted: Record<string, unknown>[] = [];
  api.mockImplementation((path, body) => {
    if (path !== "/business-events") return normal(path, body);
    submitted.push(body);
    return Promise.reject(new Error(`模拟保存失败 ${submitted.length}`));
  });
  try {
    render(<FeedbackPage />);
    await screen.findByRole("button", { name: /已发布内容/ });
    const change = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });
    const save = screen.getByRole("button", { name: "保存经营事件" });
    change("事件类型", eventType);
    change("事件发生时间", "2025-01-02T12:34");
    change("来源笔记", "21");
    change("金额（元）", "123.45");
    fireEvent.click(save);
    await screen.findByText("模拟保存失败 1");
    fireEvent.click(save);
    await screen.findByText("模拟保存失败 2");
    expect(submitted[0]).toMatchObject({ account_id: 1, publication_id: 21, event_type: eventType, amount: "123.45" });
    expect(submitted[1]).toEqual(submitted[0]);

    change("当前账号", "2");
    expect(screen.getByLabelText("事件类型")).toHaveValue("valid_lead");
    expect(screen.getByLabelText("事件发生时间")).toHaveValue("2025-01-01T00:00");
    expect(screen.getByLabelText("来源笔记")).toHaveValue("");
    expect(screen.queryByLabelText("金额（元）")).toBeNull();
    expect(screen.queryByText("模拟保存失败 2")).toBeNull();
    fireEvent.click(save);
    await screen.findByText("模拟保存失败 3");
    expect(submitted[2]).toMatchObject({ account_id: 2, publication_id: null, event_type: "valid_lead", amount: "0",
      event_time: new Date("2025-01-01T00:00").toISOString() });
    expect(submitted[2].event_key).not.toBe(submitted[0].event_key);
  } finally {
    uuid.mockRestore();
  }
});

test("account switch resets account-specific publication draft", async () => {
  render(<FeedbackPage />);
  await screen.findByLabelText("关联定位实验（可选）");
  fireEvent.change(screen.getByLabelText("标题"), { target: { value: "账号 A 草稿" } });
  fireEvent.change(screen.getByLabelText("平台笔记 ID（建议填写，用于防重）"), { target: { value: "draft-a" } });
  fireEvent.change(screen.getByLabelText("关联定位实验（可选）"), { target: { value: "11" } });
  fireEvent.change(screen.getByLabelText("当前账号"), { target: { value: "2" } });
  await waitFor(() => expect(api).toHaveBeenCalledWith("/accounts/2/positioning-experiments"));
  expect(screen.getByLabelText("标题")).toHaveValue("");
  expect(screen.getByLabelText("平台笔记 ID（建议填写，用于防重）")).toHaveValue("");
  expect(screen.getByLabelText("关联定位实验（可选）")).toHaveValue("");
});

test("account switch discards old account experiments and publication rows", async () => {
  render(<FeedbackPage />);
  expect(await screen.findByLabelText("关联定位实验（可选）")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("当前账号"), { target: { value: "2" } });
  await waitFor(() => expect(api).toHaveBeenCalledWith("/accounts/2/positioning-experiments"));
  await waitFor(() => expect(screen.queryByText("已发布内容")).not.toBeInTheDocument());
  expect(screen.queryByRole("option", { name: /跨界想法/ })).not.toBeInTheDocument();
});

test("link failure leaves publication unlinked and selector available", async () => {
  api.mockImplementation((path: string) => {
    if (path === "/accounts") return Promise.resolve({ accounts: [account] });
    if (path.includes("positioning-experiments")) return Promise.resolve({ experiments: [experiment] });
    if (path.startsWith("/publications?")) return Promise.resolve({ publications: [publication] });
    if (path.startsWith("/feedback-summary")) return Promise.resolve({ summary: {}, notes: [] });
    if (path.includes("/metrics")) return new Promise(() => {});
    if (path.includes("/positioning-experiment")) return Promise.reject(new Error("关联失败"));
    return Promise.resolve({});
  });
  render(<FeedbackPage />);
  const selector = await screen.findByLabelText("为已发布内容关联定位实验");
  fireEvent.change(selector, { target: { value: "11" } });
  fireEvent.click(screen.getByRole("button", { name: "关联定位实验" }));
  expect(await screen.findByRole("status")).toHaveTextContent("关联失败");
  expect(screen.getByLabelText("为已发布内容关联定位实验")).toBeInTheDocument();
});

test("explains event zero semantics and missing audience data without adding impressions requirement", async () => {
  render(<FeedbackPage />);
  expect(await screen.findByText(/线索和净收入为 0 仅表示已登记事件/)).toBeInTheDocument();
  expect(screen.getByText(/粉丝画像、取关、后续留存：未采集/)).toBeInTheDocument();
  fireEvent.click(await screen.findByRole("button", { name: /已发布内容/ }));
  await screen.findByRole("table");
  expect(screen.getByLabelText("曝光")).not.toBeRequired();
  fireEvent.change(screen.getByLabelText("阅读"), { target: { value: "120" } });
  fireEvent.click(screen.getByRole("button", { name: "保存快照" }));
  await screen.findByRole("status");
  expect(api).toHaveBeenCalledWith("/metrics", expect.objectContaining({ publication_id: 21, views: 120, impressions: null }));
});
