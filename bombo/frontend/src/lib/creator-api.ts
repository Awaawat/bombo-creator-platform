export type CreatorObjective = "reach" | "followers" | "leads" | "revenue";
export type Assessment = {
  classification: "none" | "adjustable" | "serious" | "refuse";
  conflict: boolean;
  expression_only_adjustment_possible: boolean;
  preserved_intent: string;
  expression_adjustments: string[];
  required_changes: string[];
  conflict_reason: string;
  risks: string[];
};
export type CreatorTopic = {
  title: string;
  audience: string;
  angle: string;
  strategy_reason: string;
  variable: string;
  hypothesis: string;
  risk: string;
  risk_level: string;
  experiment_type: string;
  core_value: string;
  references: unknown[];
};
export type TopicsResponse = {
  source_batch_id?: number;
  account_id: number;
  platform: string;
  objective: CreatorObjective;
  strategy_version: number;
  baseline: { count?: number; median?: unknown } | Record<string, unknown>;
  reference_status?: unknown;
  limitations: string[];
  topics: CreatorTopic[];
  assessment?: Assessment;
};

export class CreatorApiError extends Error {
  constructor(message: string, readonly status: number, readonly detail: unknown) {
    super(message);
    this.name = "CreatorApiError";
  }
}

export async function creatorApi<T>(
  path: string,
  body?: unknown,
  method = "POST",
): Promise<T> {
  const token = localStorage.getItem("bombo_token");
  if (!token) throw new Error("请先登录，再使用账号经营功能");
  const response = await fetch(`/api/creator${path}`, {
    method: body === undefined ? "GET" : method,
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    },
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    // FastAPI may return conflict metadata directly at the response root (409),
    // while validation and other HTTP errors commonly wrap it in `detail`.
    const [pathname] = path.split(/[?#]/, 1);
    const isTopicConflict = response.status === 409
      && /^\/accounts\/\d+\/topics$/.test(pathname)
      && data?.status === "idea_conflict";
    const detail = data?.detail ?? (isTopicConflict ? data : undefined);
    throw new CreatorApiError(
      typeof detail === "string"
        ? detail
        : response.status === 422
          ? "填写内容无效，请检查必填项和数字格式"
          : `请求失败（${response.status}），请稍后重试`,
      response.status,
      detail,
    );
  }
  return data as T;
}
export type WritingSession = {
  id: number; account_id: number; idea: string; skill_id: number | null; skill_snapshot: WritingSkill | null;
  source_batch_id?: number | null; source_topic_index?: number | null; source_topic?: CreatorTopic | null; head_version_id?: number | null;
};
export type WritingMessage = { id: number; client_turn_id?: string | null; role: 'user' | 'assistant'; state: string; text: string; reply_to_message_id?: number | null };
export type DraftVersion = { id: number; created_at: string; source: 'agent_original' | 'user'; title: string; body: string; hashtags: string[]; parent_version_id: number | null; source_message_id?: number | null };
export type WritingDetail = { session: WritingSession; messages: WritingMessage[]; versions: DraftVersion[] };
export type WritingSkill = {
  id: number;
  owner_user_id: number | null;
  name: string;
  description: string;
  instruction: string;
  status: "active" | "archived";
  version: number;
};
export type StrategyCaseRef = {
  role: string;
  case_id?: string | null;
  case_type?: string | null;
  preference_provenance?: string | null;
  maturity_status?: string | null;
  case_score?: number | null;
  title?: string | null;
  summary?: string | null;
  original_title?: string | null;
  original_summary?: string | null;
  edited_title?: string | null;
  edited_summary?: string | null;
};
export type StrategyPackage = {
  objective: string | null;
  policy_snapshot_id: number | null;
  weights: Record<string, number> | null;
  market_regime: string | null;
  limitations: Array<{code: string; message?: string}>;
  positive_cases: StrategyCaseRef[];
  contrast_cases: StrategyCaseRef[];
  edit_cases: StrategyCaseRef[];
  experiment_hypothesis: string | null;
  hard_constraints: string[] | null;
  decision_at: string;
  observation_watermark: string;
  schema_version: string;
};
export type StrategyPreview = {
  strategy_package: StrategyPackage;
  evidence: Record<string, unknown>;
  limitations: Array<{code: string; message?: string}>;
  confirmation: {
    confirmed: boolean;
    confirmable: boolean;
    reason: string | null;
    message?: string;
    fingerprint: string;
  };
  schema_version: string;
};
export type StrategyConfirmationRecord = {
  id: number;
  policy_snapshot_id: number | null;
  draft_session_id: number | null;
  fingerprint: string;
  confirmed_at: string | null;
  expires_at: string | null;
  schema_version: string;
};
export type StrategyConfirmationInput = {
  fingerprint: string;
  role_policy: string;
  draft_session_id?: number;
  policy_snapshot_id?: number;
  reference_time?: string;
  objective_mapping?: string;
  max_chars?: number;
  publication_limit?: number;
  edit_pair_limit?: number;
  retrieval_limit?: number;
  positive_min?: number;
  positive_max?: number;
  contrast_min?: number;
  contrast_max?: number;
  edit_pair_min?: number;
  edit_pair_max?: number;
  target_text?: string;
  objective?: string;
  experiment_hypothesis?: string;
  hard_constraints?: string;
};
export type StrategyConfirmationResponse = {
  confirmed: boolean;
  confirmation: StrategyConfirmationRecord;
  message: string;
  schema_version: string;
};
// Strategy fields shared by the confirmation request, the generation turn
// request and the preview query string: the server recomputes the fingerprint
// from exactly these values, so they must round-trip untouched.
export type StrategyInputParams = {
  role_policy: string;
  reference_time?: string;
  objective_mapping?: string;
  max_chars?: number;
  publication_limit?: number;
  edit_pair_limit?: number;
  retrieval_limit?: number;
  positive_min?: number;
  positive_max?: number;
  contrast_min?: number;
  contrast_max?: number;
  edit_pair_min?: number;
  edit_pair_max?: number;
  target_text?: string;
  objective?: string;
  experiment_hypothesis?: string;
  hard_constraints?: string;
};
export type StrategyPreviewParams = StrategyInputParams & {
  draft_session_id?: number;
};
// The strategy parameters attached to a generation turn after confirmation.
// `strategy_package_fingerprint` is the switch: without it the turn runs
// exactly like the legacy plain request.
export type StrategyTurnParams = StrategyInputParams & {
  draft_session_id?: number;
  strategy_package_fingerprint: string;
};
export function strategyQueryPath(params: StrategyPreviewParams): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined) continue;
    query.set(key, typeof value === 'object' ? JSON.stringify(value) : String(value));
  }
  const qs = query.toString();
  return qs ? `?${qs}` : '';
}
export function previewStrategy(accountId: number, params: StrategyPreviewParams): Promise<StrategyPreview> {
  return creatorApi<StrategyPreview>(`/accounts/${accountId}/strategy-preview${strategyQueryPath(params)}`);
}
export function confirmStrategy(accountId: number, input: StrategyConfirmationInput): Promise<StrategyConfirmationResponse> {
  return creatorApi<StrategyConfirmationResponse>(`/accounts/${accountId}/strategy-confirmation`, input);
}
export type CreatorAccount = {
  id: number;
  display_name: string;
  platform: string;
  platform_account_id: string;
};
export const metricLabels = {
  impressions: "曝光",
  views: "阅读",
  likes: "点赞",
  favorites: "收藏",
  comments: "评论",
  shares: "分享",
  followers_gained: "新增粉丝",
  profile_visits: "主页访问",
};
export type MetricKey = keyof typeof metricLabels;
export function localDatetime() {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 16);
}
