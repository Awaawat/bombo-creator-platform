import { createServer, type IncomingMessage, type Server, type ServerResponse } from "node:http";
import { timingSafeEqual } from "node:crypto";
import { pathToFileURL } from "node:url";
import { createCreatorAgent, generateCopywritingTurn, STRATEGY_CASE_FIELDS, STRATEGY_PACKAGE_FIELDS, STRATEGY_PACKAGE_SCHEMA_VERSION, type CreatorAgent, type ConflictAssessment, type Objective, type StrategyPackage, type TopicRunResult } from "./creator-agent.js";
import { getImageProvider, getMaxReferenceImages, type ImageGenerationRequest } from "./image-provider.js";

const OBJECTIVES = new Set<Objective>(["reach", "followers", "leads", "revenue"]);
const PLATFORMS = new Set(["bilibili", "xiaohongshu"]);
const DEFAULT_BODY_LIMIT = 16 * 1024;
const DEFAULT_TIMEOUT = 45_000;

export interface CreatorHttpDependencies {
  serviceSecret?: string;
  apiBaseUrl?: string;
  provider?: string;
  modelId?: string;
  apiKey?: string;
  listenHost?: string;
  bodyLimitBytes?: number;
  generationTimeoutMs?: number;
  fetchImpl?: typeof fetch;
  createAgent?: (options: { apiBaseUrl: string; accessToken: string; accountId: number; platform: "bilibili" | "xiaohongshu"; provider: string; modelId: string; apiKey: string; signal: AbortSignal; fetchImpl?: typeof fetch }) => Promise<CreatorAgent>;
  createCopywritingTurn?: (input: { idea: string; userText: string; conversation: Array<{ role: string; text: string }>; skill: { name: string; instruction: string } | null; accountStrategy: Record<string, unknown>; sourceTopic: Record<string, unknown> | null; strategyPackage?: StrategyPackage | null; provider: string; modelId: string; apiKey: string; signal: AbortSignal }) => Promise<{ title: string; body: string; hashtags: string[] }>;
}

function required(value: string | undefined, name: string): string {
  if (!value?.trim()) throw new Error(`Missing required creator service configuration: ${name}`);
  return value;
}
function configuration(deps: CreatorHttpDependencies) {
  const serviceSecret = required(deps.serviceSecret, "CREATOR_SERVICE_SECRET");
  const apiBaseUrl = required(deps.apiBaseUrl, "BOMBO_API_BASE_URL");
  let parsed: URL;
  try { parsed = new URL(apiBaseUrl); } catch { throw new Error("Invalid BOMBO_API_BASE_URL configuration"); }
  if (parsed.protocol !== "http:" && parsed.protocol !== "https:") throw new Error("Invalid BOMBO_API_BASE_URL configuration");
  const provider = required(deps.provider, "CREATOR_MODEL_PROVIDER");
  const modelId = required(deps.modelId, "CREATOR_MODEL_ID");
  const apiKey = required(deps.apiKey, "CREATOR_MODEL_API_KEY");
  const listenHost = deps.listenHost ?? "127.0.0.1";
  if (listenHost !== "127.0.0.1" && listenHost !== "::1" && listenHost !== "localhost" && listenHost !== "0.0.0.0") throw new Error("Invalid creator HTTP host configuration: use loopback or the isolated container private network interface");
  const bodyLimitBytes = deps.bodyLimitBytes ?? DEFAULT_BODY_LIMIT;
  const generationTimeoutMs = deps.generationTimeoutMs ?? DEFAULT_TIMEOUT;
  if (!Number.isSafeInteger(bodyLimitBytes) || bodyLimitBytes < 1 || !Number.isSafeInteger(generationTimeoutMs) || generationTimeoutMs < 1) throw new Error("Invalid creator service limits configuration");
  return { serviceSecret, apiBaseUrl: parsed.toString().replace(/\/$/, ""), provider, modelId, apiKey, listenHost, bodyLimitBytes, generationTimeoutMs };
}
function send(res: ServerResponse, status: number, body: unknown): void {
  if (res.destroyed || res.writableEnded) return;
  const payload = JSON.stringify(body);
  res.writeHead(status, { "content-type": "application/json; charset=utf-8", "content-length": Buffer.byteLength(payload), "cache-control": "no-store" });
  res.end(payload);
}
function sameSecret(expected: string, supplied: string | undefined): boolean {
  const expectedBytes = Buffer.from(expected); const suppliedBytes = Buffer.from(supplied ?? "");
  if (expectedBytes.length !== suppliedBytes.length) { timingSafeEqual(expectedBytes, expectedBytes); return false; }
  return timingSafeEqual(expectedBytes, suppliedBytes);
}
async function readBody(req: IncomingMessage, limit: number): Promise<Buffer> {
  const chunks: Buffer[] = []; let size = 0;
  for await (const chunk of req) {
    const bytes = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
    size += bytes.byteLength;
    if (size > limit) throw Object.assign(new Error("too large"), { statusCode: 413 });
    chunks.push(bytes);
  }
  return Buffer.concat(chunks, size);
}
type ValidatedTopicRequest = { accountId: number; platform: "bilibili" | "xiaohongshu"; objective: Objective; idea: string; confirmedAssessment?: ConflictAssessment };
type CopywritingRequest = { idea: string; userText: string; conversation: Array<{ role: "user" | "assistant"; text: string }>; skill: { name: string; instruction: string } | null; accountStrategy: Record<string, unknown>; sourceTopic: Record<string, unknown> | null; strategy_package?: StrategyPackage | null };
const COPYWRITING_KEYS = ["idea", "userText", "conversation", "skill", "accountStrategy", "sourceTopic"];
const boundedText = (value: unknown, max: number) => typeof value === "string" && value.trim().length > 0 && Array.from(value).length <= max;
/** A nullable bounded text: a missing value stays missing, it is never filled. */
const nullableText = (value: unknown, max: number) => value === null || boundedText(value, max);
const exact = (item: any, keys: readonly string[]) => item && typeof item === "object" && !Array.isArray(item) && Object.keys(item).length === keys.length && keys.every(key => Object.hasOwn(item, key));
const ISO_TIMESTAMP = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/;
const isoTimestamp = (value: unknown) => typeof value === "string" && ISO_TIMESTAMP.test(value) && !Number.isNaN(Date.parse(value));
/** The bounded text limits of one case reference; they match the service side caps. */
const STRATEGY_CASE_TITLE_MAX = 200;
const STRATEGY_CASE_SUMMARY_MAX = 400;
function validStrategyCase(value: unknown, role: "positive" | "contrast" | "edit"): boolean {
  if (!exact(value, STRATEGY_CASE_FIELDS[role])) return false;
  const item = value as Record<string, unknown>;
  if (item.role !== role) return false;
  if (!boundedText(item.case_id, 200)) return false;
  if (!nullableText(item.case_type, 100) || !nullableText(item.preference_provenance, 100) || !nullableText(item.maturity_status, 100)) return false;
  if (!(item.case_score === null || (typeof item.case_score === "number" && Number.isFinite(item.case_score)))) return false;
  if (role === "edit") return nullableText(item.original_title, STRATEGY_CASE_TITLE_MAX) && nullableText(item.original_summary, STRATEGY_CASE_SUMMARY_MAX)
    && nullableText(item.edited_title, STRATEGY_CASE_TITLE_MAX) && nullableText(item.edited_summary, STRATEGY_CASE_SUMMARY_MAX);
  return nullableText(item.title, STRATEGY_CASE_TITLE_MAX) && nullableText(item.summary, STRATEGY_CASE_SUMMARY_MAX);
}
function validStrategyWeights(value: unknown): boolean {
  if (value === null) return true;
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const weights = value as Record<string, unknown>;
  const keys = Object.keys(weights);
  return keys.length <= 64 && keys.every((key) => boundedText(key, 64) && typeof weights[key] === "number" && Number.isFinite(weights[key] as number));
}
function validStrategyLimitations(value: unknown): boolean {
  if (!Array.isArray(value) || value.length > 100) return false;
  return value.every((item) => {
    if (!item || typeof item !== "object" || Array.isArray(item)) return false;
    const limitation = item as Record<string, unknown>;
    if (!boundedText(limitation.code, 60)) return false;
    return !Object.hasOwn(limitation, "message") || limitation.message === null || boundedText(limitation.message, 500);
  });
}
function validHardConstraints(value: unknown): boolean {
  if (value === null) return true;
  if (!Array.isArray(value) || value.length > 50) return false;
  return value.every((item) => boundedText(item, 500));
}
/**
 * The strict gate of the strategy package.
 *
 * The field set must be exactly the package schema, the schema version must
 * be the known one, and every value must be bounded. A package that carries
 * an unknown field, an unknown version or an unbounded text is refused as a
 * whole: the consumer never reads a partially understood package.
 */
function validStrategyPackage(value: unknown): value is StrategyPackage {
  if (!exact(value, STRATEGY_PACKAGE_FIELDS)) return false;
  const fields = value as Record<string, unknown>;
  if (fields.schema_version !== STRATEGY_PACKAGE_SCHEMA_VERSION) return false;
  if (!nullableText(fields.objective, 500)) return false;
  if (!(fields.policy_snapshot_id === null || (Number.isSafeInteger(fields.policy_snapshot_id) && (fields.policy_snapshot_id as number) > 0))) return false;
  if (!validStrategyWeights(fields.weights)) return false;
  if (!nullableText(fields.market_regime, 200)) return false;
  if (!validStrategyLimitations(fields.limitations)) return false;
  const roles: Array<[string, "positive" | "contrast" | "edit"]> = [["positive_cases", "positive"], ["contrast_cases", "contrast"], ["edit_cases", "edit"]];
  if (!roles.every(([field, role]) => { const cases = fields[field]; return Array.isArray(cases) && cases.length <= 20 && cases.every((item) => validStrategyCase(item, role)); })) return false;
  if (!nullableText(fields.experiment_hypothesis, 1000)) return false;
  if (!validHardConstraints(fields.hard_constraints)) return false;
  if (!isoTimestamp(fields.decision_at) || !isoTimestamp(fields.observation_watermark)) return false;
  return true;
}
function validCopywritingRequest(value: unknown): value is CopywritingRequest {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const body = value as Record<string, unknown>;
  const hasPackage = Object.hasOwn(body, "strategy_package");
  if (!exact(body, hasPackage ? [...COPYWRITING_KEYS, "strategy_package"] : COPYWRITING_KEYS) || !boundedText(body.idea,4000) || !boundedText(body.userText,4000) || !Array.isArray(body.conversation) || body.conversation.length>40 || !body.accountStrategy || typeof body.accountStrategy !== "object" || Array.isArray(body.accountStrategy) || ![null,undefined].includes(body.sourceTopic as null|undefined) && (typeof body.sourceTopic !== "object" || Array.isArray(body.sourceTopic))) return false;
  if (!(body.conversation as unknown[]).every((turn:any)=>exact(turn,["role","text"]) && ["user","assistant"].includes(turn.role) && boundedText(turn.text,turn.role === 'user' ? 4000 : 132000))) return false;
  if (body.skill !== null) { const skill=body.skill as Record<string,unknown>; if (!exact(skill,["name","instruction"]) || !boundedText(skill.name,80) || !boundedText(skill.instruction,8000)) return false; }
  if (body.sourceTopic !== null && (!body.sourceTopic || Array.isArray(body.sourceTopic) || Object.keys(body.sourceTopic as object).length>16)) return false;
  if (hasPackage && body.strategy_package !== null && !validStrategyPackage(body.strategy_package)) return false;
  return true;
}
function validCopywritingResult(value: unknown): value is {title:string;body:string;hashtags:string[]} {
  if (!value || typeof value!=="object" || Array.isArray(value)) return false;
  const result=value as any;
  return Object.keys(result).length===3 && Object.hasOwn(result,"title") && Object.hasOwn(result,"body") && Object.hasOwn(result,"hashtags")
    && boundedText(result.title,200) && boundedText(result.body,20000)
    && Array.isArray(result.hashtags) && result.hashtags.length<=20 && result.hashtags.every((tag:any)=>boundedText(tag,64));
}
function validAssessment(value: any): value is ConflictAssessment {
  const keys=["classification","conflict","expression_only_adjustment_possible","preserved_intent","expression_adjustments","required_changes","conflict_reason","risks"];
  const text=(x:any)=>typeof x==="string"&&x.trim().length>0&&x.trim().length<=500;
  if (!value || typeof value!=="object" || Array.isArray(value) || Object.keys(value).length!==keys.length || !keys.every(k=>Object.hasOwn(value,k)) || !["none","adjustable","serious","refuse"].includes(value.classification) || typeof value.conflict!=="boolean" || typeof value.expression_only_adjustment_possible!=="boolean" || !text(value.preserved_intent) || !text(value.conflict_reason) || !Array.isArray(value.risks) || !value.risks.length || !value.risks.every(text) || !Array.isArray(value.expression_adjustments) || !value.expression_adjustments.every(text) || !Array.isArray(value.required_changes) || !value.required_changes.every(text)) return false;
  return value.classification==="none" ? !value.conflict && value.expression_only_adjustment_possible && !value.required_changes.length : value.classification==="adjustable" ? value.conflict && value.expression_only_adjustment_possible && !value.required_changes.length : value.classification==="serious" ? value.conflict && !value.expression_only_adjustment_possible && value.required_changes.length>0 : value.conflict;
}
function validRequest(value: unknown): value is ValidatedTopicRequest {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const body = value as Record<string, unknown>;
  if (Object.keys(body).some((key) => !["accountId", "platform", "objective", "idea", "confirmedAssessment"].includes(key)) || Object.keys(body).length !== (Object.hasOwn(body,"confirmedAssessment") ? 5 : 4)) return false;
  return Number.isSafeInteger(body.accountId) && (body.accountId as number) > 0
    && typeof body.platform === "string" && PLATFORMS.has(body.platform)
    && typeof body.objective === "string" && OBJECTIVES.has(body.objective as Objective)
    && typeof body.idea === "string" && Array.from(body.idea.trim()).length >= 1 && Array.from(body.idea.trim()).length <= 500
    && (!Object.hasOwn(body,"confirmedAssessment") || validAssessment(body.confirmedAssessment));
}
function validResult(value: unknown, request: ValidatedTopicRequest): value is TopicRunResult {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const result = value as any;
  const exactKeys = (object: any, expected: string[]) => object && typeof object === "object" && !Array.isArray(object) && Object.keys(object).length === expected.length && expected.every((key) => Object.hasOwn(object, key));
  const topicKeys = ["title", "audience", "angle", "strategy_reason", "variable", "hypothesis", "risk", "risk_level", "experiment_type", "core_value", "references"];
  const objectiveMetric: Record<Objective, string> = { reach: "views", followers: "followers_gained", leads: "leads", revenue: "revenue" };
  const expectedRiskLevel = request.confirmedAssessment ? "high" : "normal";
  const expectedExperimentType = request.confirmedAssessment ? "positioning_test" : "content_test";
  const shortText = (item: unknown): item is string => typeof item === "string" && item.trim().length > 0 && item.trim().length <= 500;
  return exactKeys(result, ["account_id", "platform", "objective", "strategy_version", "baseline", "reference_status", "limitations", "topics"])
    && result.account_id === request.accountId && result.platform === request.platform && result.objective === request.objective
    && Number.isSafeInteger(result.strategy_version) && result.strategy_version > 0
    && exactKeys(result.baseline, ["hours", "metric", "count", "median"]) && result.baseline.hours === 72
    && result.baseline.metric === objectiveMetric[request.objective]
    && Number.isSafeInteger(result.baseline.count) && result.baseline.count >= 0
    && (result.baseline.median === null || (typeof result.baseline.median === "number" && Number.isFinite(result.baseline.median)))
    && (request.platform === "xiaohongshu" ? result.reference_status === "unsupported" : ["empty", "available"].includes(result.reference_status))
    && Array.isArray(result.limitations) && result.limitations.every((item: unknown) => shortText(item))
    && Array.isArray(result.topics) && result.topics.length === 3 && result.topics.every((topic: any) => exactKeys(topic, topicKeys)
      && topicKeys.slice(0, 7).every((key) => shortText(topic[key])) && shortText(topic.core_value)
      && topic.risk_level === expectedRiskLevel && topic.experiment_type === expectedExperimentType
      && Array.isArray(topic.references) && topic.references.every((reference: any) => exactKeys(reference, ["source_id", "title", "reason"]) && Object.values(reference).every((item) => typeof item === "string" && item.trim().length > 0)))
    && new Set(result.topics.map((topic: any) => topic.title.trim())).size === 3;
}
function errorStatus(error: unknown): number {
  const message = error instanceof Error ? error.message.toLowerCase() : "";
  if (message.includes("timeout")) return 504;
  if (message.includes("refused by safety policy")) return 422;
  if (/configuration|api key|model .*unknown|model .*unavailable|econnrefused|ehostunreach|enotfound|eai_again|fetch failed/.test(message)) return 503;
  if (/bombo api returned|invalid|must return|must contain|missing core|unknown objective|strategy|baseline|reference|platform|json|topic card|index/.test(message)) return 502;
  return 500;
}

export function createCreatorHttpServer(deps: CreatorHttpDependencies = {}): Server {
  const config = configuration(deps);
  const makeAgent = deps.createAgent ?? createCreatorAgent;
  const server = createServer((req, res) => {
    void (async () => {
      const path = req.url?.split("?", 1)[0];
      if (req.method !== "POST" || !["/internal/topics", "/internal/copywriting", "/internal/generate-images"].includes(path ?? "")) { send(res, 404, { error: "not_found" }); return; }
      if (!sameSecret(config.serviceSecret, typeof req.headers["x-bombo-service-key"] === "string" ? req.headers["x-bombo-service-key"] : undefined)) { send(res, 401, { error: "unauthorized" }); return; }
      if (typeof req.headers.authorization !== "string" || !/^Bearer [^\s]+$/.test(req.headers.authorization)) { send(res, 401, { error: "unauthorized" }); return; }
      const authorization = req.headers.authorization;
      const contentType = req.headers["content-type"]?.split(";", 1)[0]?.trim().toLowerCase();
      if (contentType !== "application/json") { send(res, 415, { error: "unsupported_media_type" }); return; }
      let request: ValidatedTopicRequest;
      try {
        const limit = path === '/internal/copywriting' ? (deps.bodyLimitBytes ?? 256 * 1024)
          : path === '/internal/generate-images' ? (deps.bodyLimitBytes ?? 32 * 1024 * 1024)
          : config.bodyLimitBytes;
        const bytes = await readBody(req, limit);
        let parsed: unknown; try { parsed = JSON.parse(bytes.toString("utf8")); } catch { send(res, 400, { error: "invalid_request" }); return; }
        if (path === "/internal/copywriting") {
          if (!validCopywritingRequest(parsed)) { send(res, 400, { error: "invalid_request" }); return; }
          const controller = new AbortController(); let timedOut=false;
          const onAborted=()=>controller.abort(); const onClose=()=>{if(!res.writableEnded)controller.abort();};
          req.once("aborted",onAborted);res.once("close",onClose);
          const timer=setTimeout(()=>{timedOut=true;controller.abort();send(res,504,{error:"request_timeout"});},config.generationTimeoutMs);
          try {
            const { strategy_package: strategyPackage, ...writingInput } = parsed;
            const result = await (deps.createCopywritingTurn ?? generateCopywritingTurn)({ ...writingInput, strategyPackage: strategyPackage ?? null, provider: config.provider, modelId: config.modelId, apiKey: config.apiKey, signal: controller.signal });
            if (controller.signal.aborted) return;
            if (!validCopywritingResult(result)) { send(res, 502, { error: "invalid_upstream_response" }); return; }
            send(res, 200, result);
          } catch (error) {
            if (!controller.signal.aborted) send(res, 502, {error:"copywriting_unavailable"});
            else if(timedOut) send(res,504,{error:"request_timeout"});
          } finally {clearTimeout(timer);req.removeListener("aborted",onAborted);res.removeListener("close",onClose);}
          return;
        }
        if (path === "/internal/generate-images") {
          // Validate request shape: { referenceImageUrls, prompts, aspectRatio, provider, modelId, apiKey }
          const body = parsed as Record<string, unknown>;
          if (!Array.isArray(body.referenceImageUrls) || !Array.isArray(body.prompts)
            || body.referenceImageUrls.length !== body.prompts.length
            || body.prompts.length < 1 || body.prompts.length > 9
            || !["3:4", "1:1"].includes(body.aspectRatio as string)
            || typeof body.provider !== "string" || typeof body.apiKey !== "string") {
            send(res, 400, { error: "invalid_request" }); return;
          }
          const providerName = body.provider as string;
          const provider = getImageProvider(providerName);
          const imageRequest: ImageGenerationRequest = {
            referenceImageUrls: body.referenceImageUrls as string[],
            prompts: body.prompts as string[],
            aspectRatio: body.aspectRatio as "3:4" | "1:1",
            provider: providerName,
            modelId: (body.modelId as string) ?? config.modelId,
            apiKey: body.apiKey as string,
          };
          const controller = new AbortController(); let timedOut = false;
          const onAborted = () => controller.abort();
          const onClose = () => { if (!res.writableEnded) controller.abort(); };
          req.once("aborted", onAborted); res.once("close", onClose);
          const timer = setTimeout(() => { timedOut = true; controller.abort(); send(res, 504, {error:"request_timeout"}); }, deps.generationTimeoutMs ?? 120_000);
          try {
            const images = await provider.generate({...imageRequest, signal:controller.signal}, deps.fetchImpl);
            if (!controller.signal.aborted) send(res, 200, { images: images.map((buf) => buf.toString("base64")), provider: providerName });
          } catch {
            if (!controller.signal.aborted) send(res, 502, { error: "image_generation_failed" });
            else if (timedOut) send(res, 504, {error:"request_timeout"});
          } finally {
            clearTimeout(timer); req.removeListener("aborted", onAborted); res.removeListener("close", onClose);
          }
          return;
        }
        if (!validRequest(parsed)) { send(res, 400, { error: "invalid_request" }); return; }
        request = parsed;
      } catch (error) {
        send(res, (error as any)?.statusCode === 413 ? 413 : 400, { error: (error as any)?.statusCode === 413 ? "request_too_large" : "invalid_request" }); return;
      }
      const controller = new AbortController(); let agent: CreatorAgent | undefined; let disposed = false; let timedOut = false;
      const dispose = () => { if (!disposed && agent) { disposed = true; try { agent.dispose(); } catch { /* never expose cleanup errors */ } } };
      const abort = () => { if (!controller.signal.aborted) controller.abort(); dispose(); };
      const onAborted = () => abort();
      const onResponseClose = () => { if (!res.writableEnded) abort(); };
      req.once("aborted", onAborted); res.once("close", onResponseClose);
      const timer = setTimeout(() => { timedOut = true; abort(); send(res, 504, { error: "request_timeout" }); }, config.generationTimeoutMs);
      const aborted = new Promise<never>((_resolve, reject) => controller.signal.addEventListener("abort", () => reject(new Error(timedOut ? "request timeout" : "request aborted")), { once: true }));
      try {
        const initialize = makeAgent({ apiBaseUrl: config.apiBaseUrl, accessToken: authorization.slice("Bearer ".length), accountId: request.accountId, platform: request.platform, provider: config.provider, modelId: config.modelId, apiKey: config.apiKey, signal: controller.signal, fetchImpl: deps.fetchImpl });
        void initialize.then((created) => { agent = created; if (controller.signal.aborted) dispose(); }, () => undefined);
        agent = await Promise.race([initialize, aborted]);
        if (controller.signal.aborted) { dispose(); return; }
        if (request.confirmedAssessment) {
          const topics = await Promise.race([agent.generateConfirmedTopics({idea:request.idea.trim(),objective:request.objective,confirmedAssessment:request.confirmedAssessment}),aborted]);
          if (!validResult(topics, {...request,confirmedAssessment:true} as any)) { send(res,502,{error:"invalid_upstream_response"}); return; }
          send(res,200,{assessment:request.confirmedAssessment,topics,strategy_version:topics.strategy_version});
          return;
        }
        const result = await Promise.race([agent.assessIdea({idea:request.idea.trim(),objective:request.objective}),aborted]);
        if (!validAssessment(result.assessment)) { send(res,502,{error:"invalid_upstream_response"}); return; }
        if (result.assessment.classification === "serious") { send(res,200,{assessment:result.assessment,strategy_version:result.strategy_version,warning:true}); return; }
        if (!["none","adjustable"].includes(result.assessment.classification)) { send(res,422,{error:"policy_refusal"}); return; }
        if (!result.topics || !validResult(result.topics, {...request,confirmedPositioningConflict:false} as any)) { send(res,502,{error:"invalid_upstream_response"}); return; }
        send(res,200,{assessment:result.assessment,topics:result.topics,strategy_version:result.strategy_version});
      } catch (error) {
        if (controller.signal.aborted) { if (timedOut) send(res, 504, { error: "request_timeout" }); return; }
        send(res, errorStatus(error), { error: errorStatus(error) === 503 ? "service_unavailable" : errorStatus(error) === 502 ? "invalid_upstream_response" : errorStatus(error) === 422 ? "policy_refusal" : errorStatus(error) === 504 ? "request_timeout" : "internal_error" });
      } finally {
        clearTimeout(timer); req.removeListener("aborted", onAborted); res.removeListener("close", onResponseClose); dispose();
      }
    })();
  });
  const listen = server.listen.bind(server);
  server.listen = ((...args: any[]) => {
    if (args[0] && typeof args[0] === "object") {
      const options = args[0] as { host?: string };
      if (options.host !== undefined && options.host !== config.listenHost && !(options.host === "127.0.0.1" || options.host === "::1" || options.host === "localhost")) throw new Error("Creator HTTP server host does not match validated configuration");
      if (options.host === undefined) options.host = config.listenHost;
    } else {
      const host = typeof args[1] === "string" ? args[1] : undefined;
      if (host !== undefined && host !== config.listenHost && !(host === "127.0.0.1" || host === "::1" || host === "localhost")) throw new Error("Creator HTTP server host does not match validated configuration");
      if (typeof args[1] === "number" || args[1] === undefined) args.splice(1, 0, config.listenHost);
    }
    return (listen as any)(...args);
  }) as typeof server.listen;
  return server;
}

/** Production entry point: all model/provider settings come from server environment, never request data. */
export async function startCreatorHttpServerFromEnv(): Promise<Server> {
  const portText = process.env.CREATOR_HTTP_PORT ?? "8765";
  const port = Number(portText);
  if (!Number.isSafeInteger(port) || port < 1 || port > 65535) throw new Error("Invalid CREATOR_HTTP_PORT configuration");
  const listenHost = process.env.CREATOR_HTTP_HOST ?? "127.0.0.1";
  const server = createCreatorHttpServer({
    listenHost,
    serviceSecret: process.env.CREATOR_SERVICE_SECRET,
    apiBaseUrl: process.env.BOMBO_API_BASE_URL,
    provider: process.env.CREATOR_MODEL_PROVIDER,
    modelId: process.env.CREATOR_MODEL_ID,
    apiKey: process.env.CREATOR_MODEL_API_KEY,
  });
  await new Promise<void>((resolve, reject) => { server.once("error", reject); server.listen(port, listenHost, resolve); });
  return server;
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  void startCreatorHttpServerFromEnv().catch(() => { process.stderr.write("Creator HTTP server configuration or startup failed\\n"); process.exitCode = 1; });
}
