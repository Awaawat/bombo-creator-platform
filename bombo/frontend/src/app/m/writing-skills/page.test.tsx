import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import WritingSkillsPage from "./page";
import { creatorApi } from "@/lib/creator-api";

jest.mock("@/lib/creator-api", () => ({ creatorApi: jest.fn() }));
const api = creatorApi as jest.Mock;
const builtin = { id: 1, owner_user_id: null, name: "故事开场示例", description: "BOMBO 提供的示例 Skill", instruction: "先呈现故事钩子", version: 1, status: "active" };
const own = { id: 2, owner_user_id: 7, name: "我的故事", description: "人物故事", instruction: "按我的四段结构写", version: 1, status: "active" };

beforeEach(() => {
  api.mockReset();
  api.mockResolvedValue({ skills: [builtin, own] });
});

test("lists built-in and private skills and creates a private skill without owner input", async () => {
  api.mockImplementation((path: string, body?: { name?: string; description?: string; instruction?: string }) => path === "/writing-skills" && body ? Promise.resolve({ skill: { ...own, ...body, id: 3 } }) : Promise.resolve({ skills: [builtin, own] }));
  render(<WritingSkillsPage />);
  expect(await screen.findByText("故事开场示例")).toBeInTheDocument();
  expect(screen.getByText("我的故事")).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "添加写作 Skill" }));
  fireEvent.change(screen.getByLabelText("Skill 名称"), { target: { value: "悬疑故事结构" } });
  fireEvent.change(screen.getByLabelText("Skill 说明"), { target: { value: "开场钩子后逐层揭示" } });
  fireEvent.change(screen.getByLabelText("写作指令"), { target: { value: "先写故事，再自然加入专业知识" } });
  fireEvent.click(screen.getByRole("button", { name: "保存 Skill" }));
  await waitFor(() => expect(api).toHaveBeenCalledWith("/writing-skills", {
    name: "悬疑故事结构", description: "开场钩子后逐层揭示", instruction: "先写故事，再自然加入专业知识",
  }));
  expect(api.mock.calls.some(([path, body]) => path === "/writing-skills" && body && "owner_user_id" in body)).toBe(false);
});

test("updates with expected version and archive requires explicit confirmation", async () => {
  api.mockImplementation((path: string, body?: Record<string, unknown>) => {
    if (path === "/writing-skills" && body) return Promise.resolve({ skill: { ...own, ...body, version: 2 } });
    if (path === "/writing-skills/2") return Promise.resolve({ skill: { ...own, instruction: "更新后的专属结构", version: 2 } });
    if (path === "/writing-skills/2/archive") return Promise.resolve({ skill: { ...own, status: "archived", version: 3 } });
    return Promise.resolve({ skills: [builtin, own] });
  });
  render(<WritingSkillsPage />);
  await screen.findByText("我的故事");
  fireEvent.click(screen.getByRole("button", { name: "编辑 我的故事" }));
  fireEvent.change(screen.getByLabelText("写作指令"), { target: { value: "更新后的专属结构" } });
  fireEvent.click(screen.getByRole("button", { name: "保存 Skill" }));
  await waitFor(() => expect(api).toHaveBeenCalledWith("/writing-skills/2", {
    name: "我的故事", description: "人物故事", instruction: "更新后的专属结构", expected_version: 1,
  }, "PUT"));
  fireEvent.click(screen.getByRole("button", { name: "归档 我的故事" }));
  expect(screen.getByRole("dialog", { name: "确认归档 Skill" })).toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "确认归档" }));
  await waitFor(() => expect(api).toHaveBeenCalledWith("/writing-skills/2/archive", {}, "POST"));
});

test("shows bounded server errors and never permits editing a built-in skill", async () => {
  api.mockImplementation((path: string, body?: unknown) => {
    if (path === "/writing-skills" && body) return Promise.reject(new Error("Skill 指令不能超过 8000 字符"));
    return Promise.resolve({ skills: [builtin, own] });
  });
  render(<WritingSkillsPage />);
  await screen.findByText("故事开场示例");
  expect(screen.queryByRole("button", { name: /编辑 故事开场示例/ })).not.toBeInTheDocument();
  fireEvent.click(screen.getByRole("button", { name: "添加写作 Skill" }));
  fireEvent.change(screen.getByLabelText("Skill 名称"), { target: { value: "长指令" } });
  fireEvent.change(screen.getByLabelText("写作指令"), { target: { value: "较长的写作指令" } });
  fireEvent.click(screen.getByRole("button", { name: "保存 Skill" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Skill 指令不能超过 8000 字符");
});

test("reports an unavailable Skill list", async () => {
  api.mockRejectedValue(new Error("服务暂不可用"));
  render(<WritingSkillsPage />);
  expect(await screen.findByRole("alert")).toHaveTextContent("服务暂不可用");
});
