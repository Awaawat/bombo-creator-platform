import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import TopicsPage from "./page";
import { creatorApi } from "@/lib/creator-api";

jest.mock("@/lib/creator-api", () => ({ creatorApi: jest.fn() }));

const account = { id: 1, display_name: "测试账号", platform: "xiaohongshu", platform_account_id: "x" };
const assessment = { classification: "serious", conflict: true, expression_only_adjustment_possible: false, preserved_intent: "实用", expression_adjustments: ["调整措辞"], required_changes: ["改变主题"], conflict_reason: "会改变长期定位", risks: ["受众流失"] };
const topic = { title: "题目", audience: "新手", angle: "角度", strategy_reason: "原因", variable: "标题", hypothesis: "假设", risk: "风险", risk_level: "high", experiment_type: "positioning", core_value: "实用", references: [] };
const mockApi = creatorApi as jest.Mock;

beforeEach(() => {
  mockApi.mockReset();
  mockApi.mockImplementation((path: string) => {
    if (path === "/accounts") return Promise.resolve({ accounts: [account] });
    if (path.endsWith("/strategy")) return Promise.resolve({ strategy: { strategy_version: 1, core_values: [{ name: "实用" }] } });
    return Promise.resolve({ account_id: 1, platform: "xiaohongshu", objective: "followers", strategy_version: 1, baseline: { count: 4, median: 10 }, limitations: ["样本有限"], topics: [topic, { ...topic, title: "题目二" }, { ...topic, title: "题目三" }], assessment: { ...assessment, classification: "none" } });
  });
});

test("creator API missing token is guided to login", async () => {
  mockApi.mockRejectedValue(new Error("请先登录，再使用账号经营功能"));
  render(<TopicsPage />);
  const login = await screen.findByRole("link", { name: "前往登录" });
  expect(login).toHaveAttribute("href", "/login");
});

test("empty account list points to strategy setup", async () => {
  mockApi.mockResolvedValue({ accounts: [] });
  render(<TopicsPage />);
  expect(await screen.findByRole("link", { name: /登记账号并设置策略/ })).toHaveAttribute("href", "/m/strategy");
});

test("does not request topics without strategy core values", async () => {
  mockApi.mockImplementation((path: string) => path === "/accounts" ? Promise.resolve({ accounts: [account] }) : Promise.resolve({ strategy: { strategy_version: 1, core_values: [] } }));
  render(<TopicsPage />);
  expect(await screen.findByText(/补充核心价值/)).toBeInTheDocument();
  expect(mockApi).not.toHaveBeenCalledWith(expect.stringMatching(/topics/), expect.anything(), expect.anything());
});

test("shows successful topics and baseline evidence", async () => {
  render(<TopicsPage />);
  fireEvent.change(await screen.findByLabelText("创作想法"), { target: { value: "实用想法" } });
  fireEvent.click(screen.getByRole("button", { name: "生成 3 个选题" }));
  expect(await screen.findAllByRole("heading", { name: /题目/ })).toHaveLength(3);
  expect(screen.getByText(/样本.*4/)).toBeInTheDocument();
  expect(screen.getByText("样本有限")).toBeInTheDocument();
});

test.each(["none", "adjustable"] as const)("renders successful %s result without positioning-experiment warning", async (classification) => {
  mockApi.mockImplementation((path: string) => path === "/accounts" ? Promise.resolve({ accounts: [account] }) : path.endsWith("/strategy") ? Promise.resolve({ strategy: { strategy_version: 1, core_values: [{ name: "实用" }] } }) : Promise.resolve({ topics: [topic, topic, topic], assessment: { ...assessment, classification }, strategy_version: 1, objective: "followers", baseline: { count: 4, median: 10 }, limitations: [] }));
  render(<TopicsPage />);
  fireEvent.change(await screen.findByLabelText("创作想法"), { target: { value: "有效想法" } });
  fireEvent.click(screen.getByRole("button", { name: "生成 3 个选题" }));
  expect(await screen.findAllByRole("heading", { name: /题目/ })).toHaveLength(3);
  expect(screen.queryByText(/高风险定位实验/)).not.toBeInTheDocument();
});

test("renders serious evidence, requires explicit confirmation, and edits clear it", async () => {
  mockApi.mockImplementation((path: string, body: unknown) => {
    if (path === "/accounts") return Promise.resolve({ accounts: [account] });
    if (path.endsWith("/strategy")) return Promise.resolve({ strategy: { strategy_version: 1, core_values: [{ name: "实用" }] } });
    if (!body?.confirmation_token) return Promise.reject({ status: 409, detail: { status: "idea_conflict", assessment, confirmation_token: "signed" } });
    return Promise.resolve({ topics: [topic, topic, topic], assessment, baseline: { count: 0 }, limitations: [] });
  });
  render(<TopicsPage />);
  fireEvent.change(await screen.findByLabelText("创作想法"), { target: { value: "原想法" } });
  fireEvent.click(screen.getByRole("button", { name: "生成 3 个选题" }));
  expect(await screen.findByText("会改变长期定位")).toBeInTheDocument();
  expect(screen.getByText("受众流失")).toBeInTheDocument();
  expect(screen.getByText(/可能有误/)).toBeInTheDocument();
  expect(mockApi.mock.calls.filter((c) => c[0].includes("/topics"))).toHaveLength(1);
  fireEvent.change(screen.getByLabelText("创作想法"), { target: { value: "新想法" } });
  expect(screen.queryByText("会改变长期定位")).not.toBeInTheDocument();
});

test("changing account clears old result and ignores old request response", async () => {
  const account2 = { ...account, id: 2, display_name: "新账号" };
  let resolveOld!: (value: unknown) => void;
  mockApi.mockImplementation((path: string) => {
    if (path === "/accounts") return Promise.resolve({ accounts: [account, account2] });
    if (path.endsWith("/strategy")) return Promise.resolve({ strategy: { strategy_version: 1, core_values: [{ name: "实用" }] } });
    return new Promise((resolve) => { resolveOld = resolve; });
  });
  render(<TopicsPage />);
  fireEvent.change(await screen.findByLabelText("创作想法"), { target: { value: "旧请求" } });
  fireEvent.click(screen.getByRole("button", { name: "生成 3 个选题" }));
  fireEvent.change(screen.getByLabelText("账号"), { target: { value: "2" } });
  resolveOld({ topics: [topic, topic, topic], strategy_version: 1, objective: "followers", baseline: {}, limitations: [] });
  await waitFor(() => expect(screen.queryByRole("heading", { name: /题目/ })).not.toBeInTheDocument());
  expect(screen.getByLabelText("创作想法")).toHaveValue("旧请求");
});

test("confirmation sends token only after explicit click; confirmation failure retries without it", async () => {
  let topicCalls = 0;
  mockApi.mockImplementation((path: string, body: unknown) => {
    if (path === "/accounts") return Promise.resolve({ accounts: [account] });
    if (path.endsWith("/strategy")) return Promise.resolve({ strategy: { strategy_version: 1, core_values: [{ name: "实用" }] } });
    topicCalls += 1;
    if (topicCalls === 1) return Promise.reject({ status: 409, detail: { status: "idea_conflict", assessment, confirmation_token: "one-use" } });
    if ((body as Record<string, unknown>).confirmation_token) return Promise.reject(new Error("service failed"));
    return Promise.resolve({ topics: [topic, topic, topic], assessment, strategy_version: 1, objective: "followers", baseline: {}, limitations: [] });
  });
  render(<TopicsPage />);
  fireEvent.change(await screen.findByLabelText("创作想法"), { target: { value: "定位尝试" } });
  fireEvent.click(screen.getByRole("button", { name: "生成 3 个选题" }));
  await screen.findByText("会改变长期定位");
  expect(topicCalls).toBe(1);
  fireEvent.click(screen.getByRole("button", { name: /仍要尝试/ }));
  expect(await screen.findByText(/确认生成失败/)).toBeInTheDocument();
  expect(topicCalls).toBe(2);
  fireEvent.click(screen.getByRole("button", { name: "重新评估" }));
  expect(await screen.findAllByRole("heading", { name: /题目/ })).toHaveLength(3);
  const requests = mockApi.mock.calls.filter((c) => c[0].includes("/topics"));
  expect(requests[1][1]).toEqual({ idea: "定位尝试", objective: "followers", confirmation_token: "one-use" });
  expect(requests[2][1]).toEqual({ idea: "定位尝试", objective: "followers" });
});

test("confirmed serious result shows high-risk positioning warning and topic badges", async () => {
  mockApi.mockImplementation((path: string, body: unknown) => {
    if (path === "/accounts") return Promise.resolve({ accounts: [account] });
    if (path.endsWith("/strategy")) return Promise.resolve({ strategy: { strategy_version: 1, core_values: [{ name: "实用" }] } });
    if (!(body as Record<string, unknown>)?.confirmation_token) return Promise.reject({ status: 409, detail: { status: "idea_conflict", assessment, confirmation_token: "signed" } });
    return Promise.resolve({ topics: [topic, topic, topic], assessment, strategy_version: 1, objective: "followers", baseline: { count: 3 }, limitations: [] });
  });
  render(<TopicsPage />);
  fireEvent.change(await screen.findByLabelText("创作想法"), { target: { value: "定位实验" } });
  fireEvent.click(screen.getByRole("button", { name: "生成 3 个选题" }));
  await screen.findByText("会改变长期定位");
  fireEvent.click(screen.getByRole("button", { name: /仍要尝试/ }));
  expect(await screen.findByText(/高风险定位实验/)).toBeInTheDocument();
  expect(screen.getByText(/不会自动改变账号长期定位/)).toBeInTheDocument();
  expect(screen.getAllByText(/风险级别：高风险/)).toHaveLength(3);
  const calls = mockApi.mock.calls.filter((c) => c[0].includes("/topics"));
  expect(calls).toHaveLength(2);
  expect(calls[1][1]).toEqual({ idea: "定位实验", objective: "followers", confirmation_token: "signed" });
});

test("malicious model markup is rendered as text", async () => {
  const hostile = { ...topic, title: "<img src=x onerror=alert(1)>" };
  mockApi.mockImplementation((path: string) => path === "/accounts" ? Promise.resolve({ accounts: [account] }) : path.endsWith("/strategy") ? Promise.resolve({ strategy: { strategy_version: 1, core_values: [{ name: "实用" }] } }) : Promise.resolve({ topics: [hostile, topic, topic], assessment: { ...assessment, classification: "none" }, strategy_version: 1, objective: "followers", baseline: {}, limitations: [] }));
  render(<TopicsPage />);
  fireEvent.change(await screen.findByLabelText("创作想法"), { target: { value: "测试" } });
  fireEvent.click(screen.getByRole("button", { name: "生成 3 个选题" }));
  expect(await screen.findByRole("heading", { name: /img src=x onerror=alert\(1\)/ })).toBeInTheDocument();
  expect(document.querySelector("img")).not.toBeInTheDocument();
});

test("copyable feedback says it is not stored on the server", async () => {
  render(<TopicsPage />);
  fireEvent.change(await screen.findByLabelText("创作想法"), { target: { value: "实用想法" } });
  fireEvent.click(screen.getByRole("button", { name: "生成 3 个选题" }));
  expect(await screen.findByText("反馈未提交服务器。")).toBeInTheDocument();
  fireEvent.change(screen.getByLabelText("评估判断"), { target: { value: "reasonable" } });
  fireEvent.change(screen.getByLabelText("建议分类"), { target: { value: "none" } });
  fireEvent.change(screen.getByLabelText("反馈说明"), { target: { value: "证据合理" } });
  fireEvent.click(screen.getByRole("button", { name: "复制反馈文本" }));
  expect((await screen.findByLabelText("可复制反馈文本") as HTMLTextAreaElement).value).toContain("未提交服务器");
});
