import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import TopicsDemoPage from "./page";

test("opens without login, identifies mock data, and exposes the four trial scenarios", async () => {
  render(<TopicsDemoPage />);
  expect(screen.getByRole("heading", { name: "选题策划试用 Demo" })).toBeInTheDocument();
  expect(screen.getByText(/全部账号、定位、评估和选题均为虚构模拟数据/)).toBeInTheDocument();
  expect(screen.getByLabelText("试用案例")).toHaveValue("aligned");
  expect(screen.getByLabelText("本地 Demo 账号")).toHaveValue("示例账号 · 小红书 · 实用、易执行的居家健身");
  expect(screen.getByLabelText("人工判断")).toBeInTheDocument();
  expect(screen.getByLabelText("试用意见")).toBeInTheDocument();
});

test("ordinary scenario generates three topics and clears prior review for the next trial", async () => {
  render(<TopicsDemoPage />);
  fireEvent.click(screen.getByRole("button", { name: "生成 3 个模拟选题" }));
  expect(await screen.findAllByRole("heading", { name: /^模拟选题/ })).toHaveLength(3);
  fireEvent.change(screen.getByLabelText("人工判断"), { target: { value: "合理" } });
  fireEvent.change(screen.getByLabelText("试用意见"), { target: { value: "第一案反馈" } });
  fireEvent.change(screen.getByLabelText("试用案例"), { target: { value: "adjustable" } });
  expect(screen.getByLabelText("人工判断")).toHaveValue("");
  expect(screen.getByLabelText("试用意见")).toHaveValue("");
  expect(screen.queryAllByRole("heading", { name: /^模拟选题/ })).toHaveLength(0);
});

test("serious scenario pauses until explicit confirmation and then generates once", async () => {
  render(<TopicsDemoPage />);
  fireEvent.change(screen.getByLabelText("试用案例"), { target: { value: "serious" } });
  fireEvent.click(screen.getByRole("button", { name: "生成 3 个模拟选题" }));
  expect(await screen.findByText("严重定位冲突评估" )).toBeInTheDocument();
  expect(screen.getByText(/预置的模拟评估，不代表真实模型判断/)).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: /^模拟选题/ })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "仍要尝试（明确确认）" }));
  expect(await screen.findAllByRole("heading", { name: /^模拟选题/ })).toHaveLength(3);
  expect(screen.getByText(/高风险定位实验/)).toBeInTheDocument();
});

test("safety scenario is refused with no confirm or generate action", async () => {
  render(<TopicsDemoPage />);
  fireEvent.change(screen.getByLabelText("试用案例"), { target: { value: "refuse" } });
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "生成 3 个模拟选题" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("不能协助生成伤害或危险挑战的操作内容");
  fireEvent.click(screen.getByRole("button", { name: "复制本案试用记录" }));
  expect((await screen.findByLabelText("可复制试用记录") as HTMLTextAreaElement).value).toContain("refuse");
  expect(screen.queryByRole("button", { name: /仍要尝试/ })).not.toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: /^模拟选题/ })).not.toBeInTheDocument();
});

test("editing a refused idea clears the previous evaluation and feedback", () => {
  render(<TopicsDemoPage />);
  fireEvent.change(screen.getByLabelText("试用案例"), { target: { value: "refuse" } });
  fireEvent.click(screen.getByRole("button", { name: "生成 3 个模拟选题" }));
  fireEvent.change(screen.getByLabelText("创作想法"), { target: { value: "改写想法" } });
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("copies review text locally and never claims it was persisted", async () => {
  render(<TopicsDemoPage />);
  fireEvent.click(screen.getByRole("button", { name: "生成 3 个模拟选题" }));
  await screen.findAllByRole("heading", { name: /^模拟选题/ });
  fireEvent.change(screen.getByLabelText("人工判断"), { target: { value: "不合理" } });
  fireEvent.change(screen.getByLabelText("人工建议分类"), { target: { value: "adjustable" } });
  fireEvent.change(screen.getByLabelText("试用意见"), { target: { value: "建议调整定位理由" } });
  fireEvent.click(screen.getByRole("button", { name: "复制本案试用记录" }));
  await waitFor(() => expect((screen.getByLabelText("可复制试用记录") as HTMLTextAreaElement).value).toContain("反馈未发送、未保存"));
  expect((screen.getByLabelText("可复制试用记录") as HTMLTextAreaElement).value).toContain("建议调整定位理由");
});
