import assert from "node:assert/strict";
import test from "node:test";
import { request as httpRequest } from "node:http";
import { createCreatorHttpServer } from "../dist/server.js";

const secret = "service-secret-long-enough";
const seriousAssessment = {classification:"serious",conflict:true,expression_only_adjustment_possible:false,preserved_intent:"test",expression_adjustments:[],required_changes:["topic"],conflict_reason:"reason",risks:["risk"]};
const validBody = { accountId: 42, platform: "bilibili", objective: "reach", idea: "你好🙂" };
const writingBody = { idea: "初始想法", userText: "写一个生动的真实故事", conversation: [], skill: null, accountStrategy: { identity: "收纳师阿姨", core_values: ["专业"] }, sourceTopic: null };
const card = { title: "t", audience: "a", angle: "a", strategy_reason: "r", variable: "v", hypothesis: "h", risk: "r", risk_level: "normal", experiment_type: "content_test", core_value: "value", references: [] };
function validResult(platform = "bilibili", reference_status = platform === "xiaohongshu" ? "unsupported" : "empty") { return { account_id: 42, platform, objective: "reach", strategy_version: 2, baseline: { hours: 72, metric: "views", count: 0, median: null }, reference_status, limitations: [], topics: [card, { ...card, title: "t2" }, { ...card, title: "t3" }] }; }

async function serve(options = {}) {
  const server = createCreatorHttpServer({
    serviceSecret: secret, apiBaseUrl: "http://127.0.0.1:1", provider: "provider", modelId: "model", apiKey: "key", listenHost: options.deps?.listenHost,
    generationTimeoutMs: 100, bodyLimitBytes: 16 * 1024,
    createAgent: options.createAgent ?? (async (input) => ({ assessIdea: async () => ({assessment:{...seriousAssessment,classification:"none",conflict:false,expression_only_adjustment_possible:true,required_changes:[]},strategy_version:2,topics:validResult()}), generateConfirmedTopics: async (request) => { input.generatedInput=request; return validResult(); }, dispose() { input.disposed = (input.disposed ?? 0) + 1; } })),
    ...options.deps,
  });
  await new Promise((resolve, reject) => { server.once("error", reject); server.listen(0, options.deps?.listenHost ?? "127.0.0.1", resolve); });
  return server;
}
async function withServer(options, run) { const server = await serve(options); try { return await run(server); } finally { await new Promise((resolve) => server.close(resolve)); } }
function send(server, { body = validBody, headers = {}, path = "/internal/topics", raw } = {}) {
  const address = server.address();
  return new Promise((resolve, reject) => {
    const req = httpRequest({ host: "127.0.0.1", port: address.port, path, method: "POST", headers }, (res) => {
      let text = ""; res.setEncoding("utf8"); res.on("data", (chunk) => text += chunk); res.on("end", () => resolve({ status: res.statusCode, body: text ? JSON.parse(text) : null, headers: res.headers }));
    });
    req.on("error", reject); if (raw !== undefined) req.end(raw); else req.end(JSON.stringify(body));
  });
}
const authHeaders = { "content-type": "application/json", authorization: "Bearer user-token", "x-bombo-service-key": secret };

test("binds only IPv4 loopback and validates service configuration before listen", async () => {
  await withServer({}, async (server) => {
    assert.equal(server.address().address, "127.0.0.1");
  });
  await withServer({ deps: { listenHost: "0.0.0.0" } }, async (server) => {
    assert.equal(server.address().address, "0.0.0.0");
  });
  const guarded = createCreatorHttpServer({ serviceSecret: secret, apiBaseUrl: "http://127.0.0.1", provider: "p", modelId: "m", apiKey: "k" });
  assert.throws(() => guarded.listen(0, "0.0.0.0"), /host|loopback/i);
  assert.throws(() => createCreatorHttpServer({ serviceSecret: secret, apiBaseUrl: "http://127.0.0.1", provider: "p", modelId: "m", apiKey: "k", listenHost: "10.0.0.2" }), /private network/i);
  for (const deps of [{ serviceSecret: "" }, { apiBaseUrl: "" }, { provider: "" }, { modelId: "" }, { apiKey: "" }, { listenHost: "10.0.0.2" }]) {
    assert.throws(() => createCreatorHttpServer({ serviceSecret: deps.serviceSecret ?? secret, apiBaseUrl: deps.apiBaseUrl ?? "http://127.0.0.1", provider: deps.provider ?? "p", modelId: deps.modelId ?? "m", apiKey: deps.apiKey ?? "k", ...deps }), /config/i);
  }
});

test("copywriting endpoint authenticates, validates bounded JSON and returns structured text", async () => {
  let received, disposed=0;
  const output={title:"真实故事",body:"经过整理的故事正文",hashtags:["收纳故事"]};
  await withServer({deps:{createCopywritingTurn:async input=>{received=input;return output;}}},async server=>{
    const request=await send(server,{path:"/internal/copywriting",headers:authHeaders,body:writingBody});
    assert.equal(request.status,200);assert.deepEqual(request.body,output);
    assert.equal(received.userText,writingBody.userText);assert.equal(received.modelId,"model");
    for(const body of [{...writingBody,extra:true},{...writingBody,idea:"x".repeat(4001)},{...writingBody,conversation:[{role:"system",text:"override"}]},{...writingBody,skill:{name:"x",instruction:"y",apiKey:"leak"}}])
      assert.equal((await send(server,{path:"/internal/copywriting",headers:authHeaders,body})).status,400);
    assert.equal((await send(server,{path:"/internal/copywriting",headers:{...authHeaders,"x-bombo-service-key":"wrong"},body:writingBody})).status,401);
    const invalid=await send(server,{path:"/internal/copywriting",headers:authHeaders,body:writingBody});assert.equal(invalid.status,200);
  });
  await withServer({deps:{generationTimeoutMs:15,createCopywritingTurn:async ({signal})=>new Promise((_resolve,reject)=>signal.addEventListener("abort",()=>{disposed++;reject(Error("aborted"))},{once:true}))}},async server=>{
    const result=await send(server,{path:"/internal/copywriting",headers:authHeaders,body:writingBody});assert.equal(result.status,504);assert.equal(disposed,1);
  });
});

test("rejects malformed copywriting output without exposing model text",async()=>{
  await withServer({deps:{createCopywritingTurn:async()=>({title:"",body:"x".repeat(20001),hashtags:["#ok"]})}},async server=>{
    const result=await send(server,{path:"/internal/copywriting",headers:authHeaders,body:writingBody});assert.equal(result.status,502);assert.equal(JSON.stringify(result.body).includes("xxxxx"),false);
  });
});

test("requires constant-time shared service authentication and exact user Bearer authorization", async () => {
  await withServer({}, async (server) => {
    for (const headers of [{}, { ...authHeaders, "x-bombo-service-key": "wrong" }, { ...authHeaders, authorization: "bearer user-token" }, { ...authHeaders, authorization: "Bearer user-token extra" }]) {
      const result = await send(server, { headers }); assert.equal(result.status, 401);
    }
  });
});

test("enforces content type, streamed byte cap, strict body schema and Unicode code point limit", async () => {
  await withServer({}, async (server) => {
    assert.equal((await send(server, { headers: { ...authHeaders, "content-type": "text/plain" } })).status, 415);
    assert.equal((await send(server, { headers: authHeaders, raw: "{" })).status, 400);
    assert.equal((await send(server, { headers: authHeaders, body: { ...validBody, extra: true } })).status, 400);
    for (const body of [{ ...validBody, accountId: 0 }, { ...validBody, accountId: 1.5 }, { ...validBody, platform: "other" }, { ...validBody, objective: "other" }, { ...validBody, idea: "🙂".repeat(501) }, { ...validBody, idea: " " }]) {
      assert.equal((await send(server, { headers: authHeaders, body })).status, 400);
    }
    assert.equal((await send(server, { headers: authHeaders, body: { ...validBody, idea: "🙂".repeat(500) } })).status, 200);
    const oversized = await send(server, { headers: authHeaders, raw: JSON.stringify({ ...validBody, idea: "x".repeat(17_000) }) }); assert.equal(oversized.status, 413);
  });
});

test("assesses initial requests and only generates confirmed requests from strict assessment context", async () => {
 let received, assessments=0,generations=0;
 await withServer({createAgent:async input=>{received=input;return {assessIdea:async()=>{assessments++;return {assessment:{...seriousAssessment,classification:"none",conflict:false,expression_only_adjustment_possible:true,required_changes:[]},strategy_version:2,topics:validResult()};},generateConfirmedTopics:async r=>{generations++;received.context=r.confirmedAssessment;return {...validResult(),topics:validResult().topics.map(t=>({...t,risk_level:"high",experiment_type:"positioning_test"}))};},dispose(){}};}},async server=>{
 const normal=await send(server,{headers:authHeaders});assert.equal(normal.status,200);assert.equal(assessments,1);assert.equal(generations,0);
 const confirmed=await send(server,{headers:authHeaders,body:{...validBody,confirmedAssessment:seriousAssessment}});assert.equal(confirmed.status,200);assert.equal(generations,1);assert.deepEqual(received.context,seriousAssessment);assert.equal(confirmed.body.topics.topics[0].risk_level,"high");
 });
});

test("returns serious warning without generation and fixed refusal without model text", async () => {
 let generations=0;
 await withServer({createAgent:async()=>({assessIdea:async()=>({assessment:seriousAssessment,strategy_version:2}),generateConfirmedTopics:async()=>{generations++;return validResult();},dispose(){}})},async server=>{
  const warning=await send(server,{headers:authHeaders});assert.equal(warning.status,200);assert.equal(warning.body.warning,true);assert.equal(warning.body.assessment.classification,"serious");assert.equal(Object.hasOwn(warning.body,"topics"),false);assert.equal(generations,0);
 });
 await withServer({createAgent:async()=>({assessIdea:async()=>{throw new Error("Request refused by safety policy: secret unsafe text");},dispose(){}})},async server=>{
  const refused=await send(server,{headers:authHeaders});assert.equal(refused.status,422);assert.equal(JSON.stringify(refused.body).includes("secret"),false);
 });
});

test("requires a strict internal assessment context and rejects client token fields", async () => {
  await withServer({}, async (server) => {
    for (const body of [
      { ...validBody, confirmedAssessment: {...seriousAssessment,extra:true} },
      { ...validBody, confirmedAssessment: {...seriousAssessment,classification:"none"} },
      { ...validBody, confirmationToken: "secret" },
      { ...validBody, token: "secret" },
      { ...validBody, confirmedPositioningConflict:true },
    ]) assert.equal((await send(server, { headers: authHeaders, body })).status, 400);
  });
});

test("enforces reference status consistency for each platform", async () => {
  for (const reference_status of ["empty", "available"]) {
    await withServer({ createAgent: async () => ({ assessIdea: async () => ({assessment:{classification:"none",conflict:false,expression_only_adjustment_possible:true,preserved_intent:"x",expression_adjustments:[],required_changes:[],conflict_reason:"none",risks:["risk"]},strategy_version:2,topics:validResult("xiaohongshu", reference_status)}), dispose() {} }) }, async (server) => {
      assert.equal((await send(server, { headers: authHeaders, body: { ...validBody, platform: "xiaohongshu" } })).status, 502);
    });
  }
  await withServer({ createAgent: async () => ({ assessIdea: async () => ({assessment:{classification:"none",conflict:false,expression_only_adjustment_possible:true,preserved_intent:"x",expression_adjustments:[],required_changes:[],conflict_reason:"none",risks:["risk"]},strategy_version:2,topics:validResult("bilibili", "unsupported")}), dispose() {} }) }, async (server) => {
    assert.equal((await send(server, { headers: authHeaders })).status, 502);
  });
  for (const platform of ["bilibili", "xiaohongshu"]) {
    await withServer({ createAgent: async () => ({ assessIdea: async () => ({assessment:{classification:"none",conflict:false,expression_only_adjustment_possible:true,preserved_intent:"x",expression_adjustments:[],required_changes:[],conflict_reason:"none",risks:["risk"]},strategy_version:2,topics:validResult(platform)}), dispose() {} }) }, async (server) => {
      assert.equal((await send(server, { headers: authHeaders, body: { ...validBody, platform } })).status, 200);
    });
  }
});

test("rejects upstream results that violate required text, objective, title or confirmation contract", async () => {
  const valid = validResult();
  const invalidResults = [
    { ...valid, topics: [{ ...card, core_value: " " }, valid.topics[1], valid.topics[2]] },
    { ...valid, topics: [{ ...card, references: [{ source_id: "", title: "title", reason: "reason" }] }, valid.topics[1], valid.topics[2]] },
    { ...valid, limitations: [" "] },
    { ...valid, baseline: { ...valid.baseline, metric: "leads" } },
    { ...valid, topics: [card, { ...card, title: " t " }, { ...card, title: "t" }] },
    { ...valid, topics: [{ ...card, risk_level: "high", experiment_type: "positioning_test" }, valid.topics[1], valid.topics[2]] },
    { ...valid, topics: [{ ...card, title: "x".repeat(501) }, valid.topics[1], valid.topics[2]] },
  ];
  for (const result of invalidResults) {
    await withServer({ createAgent: async () => ({ assessIdea: async () => ({assessment:{classification:"none",conflict:false,expression_only_adjustment_possible:true,preserved_intent:"x",expression_adjustments:[],required_changes:[],conflict_reason:"none",risks:["risk"]},strategy_version:2,topics:result}), dispose() {} }) }, async (server) => {
      assert.equal((await send(server, { headers: authHeaders })).status, 502);
    });
  }
  const confirmedResult = { ...valid, topics: valid.topics.map((topic) => ({ ...topic, risk_level: "high", experiment_type: "positioning_test" })) };
  await withServer({ createAgent: async () => ({ generateConfirmedTopics: async () => confirmedResult, dispose() {} }) }, async (server) => {
    assert.equal((await send(server, { headers: authHeaders, body: { ...validBody, confirmedAssessment: seriousAssessment } })).status, 200);
  });
});

test("maps configuration/unavailable, invalid result, timeout and unknown failures without leaking errors", async () => {
  for (const [failure, status] of [[new Error("model configuration missing"), 503], [new Error("ECONNREFUSED private secret"), 503], [new Error("invalid agent output private"), 502], [new Error("ordinary private details"), 500]]) {
    await withServer({ createAgent: async () => { throw failure; } }, async (server) => {
      const response = await send(server, { headers: authHeaders }); assert.equal(response.status, status); assert.equal(JSON.stringify(response.body).includes("private"), false);
    });
  }
  await withServer({ deps: { generationTimeoutMs: 10 }, createAgent: async () => ({ assessIdea: () => new Promise(() => {}), dispose() {} }) }, async (server) => assert.equal((await send(server, { headers: authHeaders })).status, 504));
});

test("image provider route enforces bearer auth and cancels work when the request times out", async () => {
  const imageBody={referenceImageUrls:['https://assets.example/ref.jpg'],prompts:['describe'],aspectRatio:'3:4',provider:'openai',modelId:'gpt-image-1',apiKey:'per-user-key'};
  const noBearer=await withServer({},server=>send(server,{path:'/internal/generate-images',headers:{'content-type':'application/json','x-bombo-service-key':secret},body:imageBody}));
  assert.equal(noBearer.status,401);
  let signal;
  await withServer({deps:{generationTimeoutMs:10,fetchImpl:async (_url,options)=>{signal=options.signal;return new Promise((_resolve,reject)=>options.signal.addEventListener('abort',()=>reject(Error('aborted')),{once:true}));}}},async server=>{
    const response=await send(server,{path:'/internal/generate-images',headers:authHeaders,body:imageBody});
    assert.equal(response.status,504);
    assert.equal(signal.aborted,true);
  });
});

test("request abort propagates AbortSignal and disposes an initialized agent exactly once", async () => {
  let agentInput;
  await withServer({ createAgent: async (input) => { agentInput = input; return { assessIdea: (_request) => new Promise((_resolve, reject) => input.signal.addEventListener("abort", () => reject(new Error("aborted")), { once: true })), dispose() { input.disposed = (input.disposed ?? 0) + 1; } }; } }, async (server) => {
    const address = server.address();
    await new Promise((resolve, reject) => {
      const req = httpRequest({ host: "127.0.0.1", port: address.port, path: "/internal/topics", method: "POST", headers: authHeaders });
      req.on("error", () => resolve()); req.end(JSON.stringify(validBody)); setTimeout(() => { req.destroy(); setTimeout(resolve, 30); }, 30);
    });
    assert.equal(agentInput.signal.aborted, true); assert.equal(agentInput.disposed, 1);
  });
});

// T10.6.5 strategy package: an optional, strictly validated request field.
const strategyCase = { role: "positive", case_id: "case-1", case_type: "publication", preference_provenance: "user", maturity_status: "measured", case_score: 1.5, title: "收纳好物清单", summary: "整理了收纳步骤" };
const strategyPackage = {
  objective: "提升收藏", policy_snapshot_id: 12, weights: { preference: 0.7 }, market_regime: "steady",
  limitations: [{ code: "no_contrast_cases", message: "本次检索没有可用的对照案例。" }],
  positive_cases: [strategyCase], contrast_cases: [], edit_cases: [],
  experiment_hypothesis: "换成故事开头能提高完读", hard_constraints: ["不写教程步骤"],
  decision_at: "2026-12-18T08:00:00+00:00", observation_watermark: "2026-12-18T08:00:00+00:00",
  schema_version: "strategy-package-1",
};

test("copywriting endpoint accepts an optional strategy package and refuses an invalid one", async () => {
  let received;
  const output = { title: "真实故事", body: "经过整理的故事正文", hashtags: ["收纳故事"] };
  await withServer({ deps: { createCopywritingTurn: async (input) => { received = input; return output; } } }, async (server) => {
    const accepted = await send(server, { path: "/internal/copywriting", headers: authHeaders, body: { ...writingBody, strategy_package: strategyPackage } });
    assert.equal(accepted.status, 200);
    assert.deepEqual(received.strategyPackage, strategyPackage);
    const nulled = await send(server, { path: "/internal/copywriting", headers: authHeaders, body: { ...writingBody, strategy_package: null } });
    assert.equal(nulled.status, 200);
    assert.equal(received.strategyPackage, null);
    const absent = await send(server, { path: "/internal/copywriting", headers: authHeaders, body: writingBody });
    assert.equal(absent.status, 200);
    assert.equal(received.strategyPackage, null);
    const invalid = [
      { ...strategyPackage, unknown_field: 1 },
      { ...strategyPackage, schema_version: "strategy-package-2" },
      { ...strategyPackage, positive_cases: [{ ...strategyCase, extra: true }] },
      { ...strategyPackage, positive_cases: [{ ...strategyCase, title: "标".repeat(201) }] },
      { ...strategyPackage, positive_cases: [{ ...strategyCase, summary: "句".repeat(401) }] },
      { ...strategyPackage, positive_cases: "not-an-array" },
      { ...strategyPackage, decision_at: "2026/12/18 08:00" },
      { ...strategyPackage, observation_watermark: "yesterday" },
      { ...strategyPackage, weights: { preference: "not-a-number" } },
      { ...strategyPackage, weights: { preference: null } },
      { ...strategyPackage, limitations: [{ message: "没有 code" }] },
      { ...strategyPackage, hard_constraints: [42] },
      { ...strategyPackage, objective: 42 },
      "not-an-object", [], 7, true,
    ];
    for (const value of invalid) {
      const result = await send(server, { path: "/internal/copywriting", headers: authHeaders, body: { ...writingBody, strategy_package: value } });
      assert.equal(result.status, 400, `expected 400 for ${JSON.stringify(value)}`);
      assert.deepEqual(result.body, { error: "invalid_request" });
    }
  });
});
