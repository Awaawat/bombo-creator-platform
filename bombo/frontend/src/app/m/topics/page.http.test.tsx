import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import TopicsPage from "./page";

const originalFetch = global.fetch;
const account = { id: 3, display_name: "示例", platform: "xiaohongshu", platform_account_id: "demo" };
const idea = "周末备餐";
const serious = {
  classification: "serious", conflict: true, expression_only_adjustment_possible: false,
  preserved_intent: "节省时间", expression_adjustments: [], required_changes: ["改变受众"],
  conflict_reason: "面向不同群体", risks: ["老读者不适用"],
};
const warning = { status: "idea_conflict", assessment: serious, confirmation_token: "test-confirmation" };
function result(classification: "none" | "adjustable" | "serious", objective = "followers") {
  const highRisk = classification === "serious";
  return {
    account_id: 3, platform: account.platform, objective, strategy_version: 1,
    baseline: { count: 0, median: null }, limitations: [],
    assessment: highRisk ? serious : {
      ...serious, classification, conflict: classification === "adjustable", required_changes: [], risks: [],
      expression_only_adjustment_possible: true,
      expression_adjustments: classification === "adjustable" ? ["改用通勤场景"] : [],
      conflict_reason: classification === "adjustable" ? "措辞偏离定位" : "符合账号定位",
    },
    topics: ["备餐清单", "采购顺序", "时间安排"].map(title => ({
      title, audience: "上班族", angle: "省时", strategy_reason: "易用", variable: "标题",
      hypothesis: "方便执行", risk: "备餐成本", risk_level: highRisk ? "high" : "normal",
      experiment_type: highRisk ? "positioning_test" : "content_test", core_value: "实用", references: [],
    })),
  };
}

async function openPage(...responses: [number, unknown][]) {
  localStorage.setItem("bombo_token", "demo-only");
  const requests: unknown[] = [];
  const reply = (status: number, body: unknown) => ({ ok: status === 200, status, json: async () => body });
  global.fetch = jest.fn(async (path: string, init: RequestInit) => {
    if (path === "/api/creator/accounts") return reply(200, { accounts: [account] });
    if (path === "/api/creator/accounts/3/strategy") return reply(200, { strategy: { strategy_version: 1, core_values: [{ name: "实用" }] } });
    if (path !== "/api/creator/accounts/3/topics" || init.method !== "POST") throw Error("Unexpected request");
    requests.push(JSON.parse(String(init.body)));
    const next = responses.shift();
    if (!next) throw Error("Unexpected extra request");
    return reply(...next);
  }) as jest.Mock;
  render(<TopicsPage />);
  fireEvent.change(await screen.findByLabelText("创作想法"), { target: { value: idea } });
  const generate = screen.getByRole("button", { name: "生成 3 个选题" });
  await waitFor(() => expect(generate).toBeEnabled());
  fireEvent.click(generate);
  return { requests, generate };
}

afterEach(() => {
  global.fetch = originalFetch;
  localStorage.removeItem("bombo_token");
});

test("top-level FastAPI conflict pauses generation until explicit confirmation", async () => {
  const { requests } = await openPage([409, warning], [200, result("serious")]);
  const confirm = await screen.findByRole("button", { name: /仍要尝试/ });
  expect(screen.getByText("面向不同群体")).toBeVisible();
  expect(screen.queryByRole("heading", { name: /备餐清单/ })).toBeNull();
  expect(requests).toEqual([{ idea, objective: "followers" }]);
  fireEvent.click(confirm);
  expect(await screen.findByText(/高风险定位实验/)).toBeVisible();
  expect(requests).toEqual([{ idea, objective: "followers" }, { idea, objective: "followers", confirmation_token: "test-confirmation" }]);
  expect(screen.queryByRole("button", { name: /仍要尝试/ })).toBeNull();
  expect(screen.getByRole("region", { name: "定位评估依据" })).toHaveTextContent("老读者不适用");
  expect(screen.queryByText(/test-confirmation/)).toBeNull();
});

test.each(["none", "adjustable"] as const)("shows assessment evidence for %s results", async classification => {
  await openPage([200, result(classification)]);
  await screen.findByRole("heading", { name: /备餐清单/ });
  const evidence = screen.getByRole("region", { name: "定位评估依据" });
  expect(evidence).toHaveTextContent(classification);
  expect(evidence).toHaveTextContent("节省时间");
  expect(evidence).toHaveTextContent(classification === "none" ? "符合账号定位" : "措辞偏离定位");
  if (classification === "adjustable") expect(evidence).toHaveTextContent("改用通勤场景");
  expect(screen.queryByRole("button", { name: /仍要尝试/ })).toBeNull();
});

test.each(["reach", "followers"])("fresh %s result has no feedback from the previous generation", async objective => {
  const { generate } = await openPage([200, result("none")], [200, result("adjustable", objective)]);
  fireEvent.change(await screen.findByLabelText("评估判断"), { target: { value: "unreasonable" } });
  fireEvent.change(screen.getByLabelText("建议分类"), { target: { value: "serious" } });
  fireEvent.change(screen.getByLabelText("反馈说明"), { target: { value: "上次反馈" } });
  fireEvent.click(screen.getByRole("button", { name: "复制反馈文本" }));
  await screen.findByLabelText("可复制反馈文本");
  if (objective !== "followers") fireEvent.change(screen.getByLabelText("目标"), { target: { value: objective } });
  fireEvent.click(generate);
  expect(await screen.findByLabelText("评估判断")).toHaveValue("");
  expect(screen.getByLabelText("建议分类")).toHaveValue("");
  expect(screen.getByLabelText("反馈说明")).toHaveValue("");
  expect(screen.queryByLabelText("可复制反馈文本")).toBeNull();
});

test("422 shows a fixed hint without model text, confirmation, or retry", async () => {
  const { requests } = await openPage([422, { ...warning, detail: "raw refusal" }]);
  expect(await screen.findByRole("alert")).toHaveTextContent("该想法无法继续处理");
  expect(screen.queryByText(/raw refusal|面向不同群体|test-confirmation/)).toBeNull();
  expect(screen.queryByRole("button", { name: /仍要尝试/ })).toBeNull();
  expect(requests).toHaveLength(1);
});
