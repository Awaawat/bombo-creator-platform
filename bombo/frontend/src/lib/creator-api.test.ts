import { creatorApi, CreatorApiError } from "./creator-api";

describe("creatorApi conflict responses", () => {
  const originalFetch = global.fetch;
  const originalStorage = Object.getOwnPropertyDescriptor(globalThis, "localStorage");

  beforeEach(() => {
    Object.defineProperty(globalThis, "localStorage", {
      configurable: true,
      value: { getItem: () => "isolated-test-token" },
    });
  });

  afterEach(() => {
    global.fetch = originalFetch;
    if (originalStorage) Object.defineProperty(globalThis, "localStorage", originalStorage);
    else Reflect.deleteProperty(globalThis, "localStorage");
  });

  test.each([
    ["/publications", { status: "idea_conflict", confirmation_token: "unrelated" }, undefined],
    ["/accounts/1/topics", { status: "strategy_changed" }, undefined],
    ["/accounts/1/topics", { detail: "账号策略已更新" }, "账号策略已更新"],
  ] as const)("keeps ordinary 409 handling for %s (%j)", async (path, payload, detail) => {
    global.fetch = jest.fn().mockResolvedValue({ ok: false, status: 409, json: async () => payload });
    await expect(creatorApi(path, {})).rejects.toMatchObject({ status: 409, detail });
  });

  test.each(["/accounts/1/topics", "/accounts/1/topics?source=demo"])("keeps the top-level 409 assessment and confirmation token for %s", async (path) => {
    const body = {
      status: "idea_conflict",
      assessment: {
        classification: "serious",
        conflict: true,
        expression_only_adjustment_possible: false,
        preserved_intent: "实用",
        expression_adjustments: [],
        required_changes: ["更换主题"],
        conflict_reason: "与定位冲突",
        risks: ["受众流失"],
      },
      confirmation_token: "isolated-one-use-token",
    };
    global.fetch = jest.fn().mockResolvedValue({
      ok: false,
      status: 409,
      json: async () => body,
    }) as jest.Mock;

    await expect(creatorApi(path, { idea: "test", objective: "followers" }))
      .rejects.toMatchObject({
        name: "CreatorApiError",
        status: 409,
        detail: body,
      } satisfies Partial<CreatorApiError>);
  });
});
