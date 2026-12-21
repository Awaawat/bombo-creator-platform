"""Manual creator strategy and feedback foundation. No platform login or AI calls."""
import asyncio
import json
import math
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional
import os
import httpx
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, File, Header, HTTPException, Query, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, HttpUrl
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from src.services import creator_copywriting as copywriting
from src.services import creator_images as images
from src.services import creator_feedback_learning as feedback_learning
from src.services import image_credentials as creds
from src.services.image_storage import image_store
from src.services import creator_experiments as experiments
from src.services.auth_service import get_auth_service
from src.services.creator_review import account_baseline, rate
from src.services.creator_references import Preferences, save_reference
from src.utils.database import get_db_session

creator_router = APIRouter(prefix="/api/creator", tags=["creator"])

# Hold strong references to running image-generation tasks so asyncio doesn't GC them
_running_image_tasks: set[asyncio.Task] = set()


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AccountCreateRequest(Input):
    platform: Literal["xiaohongshu", "bilibili"] = "xiaohongshu"
    platform_account_id: str = Field(min_length=1, max_length=128)
    display_name: str = Field(min_length=1, max_length=128)
    profile_url: Optional[HttpUrl] = None


class CoreValue(Input):
    name: str = Field(min_length=1, max_length=100)
    priority: Literal["primary", "secondary"] = "primary"
    locked: bool = True


class StrategyRequest(Input):
    expected_version: int = Field(0, ge=0)
    target_audience: List[str] = Field(default_factory=list, max_length=20)
    identity: str = Field("", max_length=1000)
    core_values: List[CoreValue] = Field(default_factory=list, max_length=10)
    value_carriers: List[str] = Field(default_factory=list, max_length=30)
    content_directions: List[str] = Field(default_factory=list, max_length=30)
    business_objectives: List[str] = Field(default_factory=list, max_length=20)
    tone: str = Field("", max_length=2000)
    visual_style: str = Field("", max_length=2000)
    hard_constraints: List[str] = Field(default_factory=list, max_length=30)
    forbidden_patterns: List[str] = Field(default_factory=list, max_length=30)


class WritingSkillCreateRequest(Input):
    name: str = Field(min_length=1, max_length=80)
    description: str = Field("", max_length=240)
    instruction: str = Field(min_length=1, max_length=8000)


class WritingSkillUpdateRequest(WritingSkillCreateRequest):
    expected_version: int = Field(ge=1)


class WritingSessionCreateRequest(Input):
    account_id: int = Field(gt=0)
    idea: str = Field(min_length=1, max_length=4000)
    skill_id: Optional[int] = Field(None, gt=0)
    source_batch_id: Optional[int] = Field(None, gt=0)
    source_experiment_id: Optional[int] = Field(None, gt=0)
    source_topic_index: Optional[int] = Field(None, ge=0, le=2)


class StrategyPackageFields(BaseModel):
    """The strategy inputs one strategy package is described by.

    The fingerprint of a strategy package is computed from exactly these
    fields, so the preview, the confirmation and the generation share one
    model: a client that confirmed a package sends the very same values
    again when it generates with it, and the server can rebuild the package
    and recompute the fingerprint from them.
    """
    reference_time: Optional[datetime] = None
    role_policy: Optional[str] = Field(None, max_length=2000)
    objective_mapping: Optional[str] = Field(None, max_length=2000)
    max_chars: int = Field(4000, ge=1, le=feedback_learning.MAX_CASE_CONTEXT_CHARS)
    publication_limit: int = Field(20, ge=1, le=feedback_learning.MAX_PUBLICATION_LIMIT)
    edit_pair_limit: int = Field(10, ge=1, le=feedback_learning.MAX_EDIT_PAIR_LIMIT)
    retrieval_limit: int = Field(10, ge=1, le=feedback_learning.MAX_RETRIEVAL_LIMIT)
    positive_min: int = Field(1, ge=1, le=5)
    positive_max: int = Field(3, ge=1, le=5)
    contrast_min: int = Field(1, ge=0, le=5)
    contrast_max: int = Field(2, ge=0, le=5)
    edit_pair_min: int = Field(1, ge=0, le=5)
    edit_pair_max: int = Field(2, ge=0, le=5)
    target_text: Optional[str] = Field(None, max_length=2000)
    objective: Optional[str] = Field(None, max_length=500)
    experiment_hypothesis: Optional[str] = Field(None, max_length=1000)
    hard_constraints: Optional[str] = Field(None, max_length=2000)


# The strategy parameters a generation request may carry. A request without
# them behaves exactly as it did before T10.6.6.
STRATEGY_INPUT_FIELDS = frozenset(StrategyPackageFields.model_fields)


class WritingTurnRequest(Input, StrategyPackageFields):
    client_turn_id: UUID
    text: str = Field(min_length=1, max_length=4000)
    # The fingerprint of the strategy package the client confirmed. It is
    # the switch between the plain generation and the strategy generation:
    # without it the turn runs without a strategy package, with it the
    # server rebuilds the package, recomputes the fingerprint and opens the
    # confirmation gate before any model is called.
    strategy_package_fingerprint: Optional[str] = Field(None, min_length=16, max_length=128)


class WritingAcceptRequest(Input):
    agent_message_id: int = Field(gt=0)


class PublicationRequest(Input):
    account_id: int = Field(gt=0)
    platform_content_id: Optional[str] = Field(None, min_length=1, max_length=128)
    positioning_experiment_id: Optional[int] = Field(None, gt=0)
    title: str = Field(min_length=1, max_length=1000)
    content_url: Optional[HttpUrl] = None
    published_at: datetime
    objective: Literal["reach", "followers", "leads", "revenue"] = "reach"
    content_features: Dict[str, Any] = Field(default_factory=dict)


class PositioningExperimentLinkRequest(Input):
    experiment_id: int = Field(gt=0)


class PublicationSourceRequest(Input):
    draft_version_id: Optional[int] = Field(None, gt=0)
    image_session_id: Optional[int] = Field(None, gt=0)
    supersedes_id: Optional[int] = Field(None, gt=0)
    correction_reason: Optional[str] = Field(None, min_length=1, max_length=500)


class FeedbackScoreRequest(Input):
    window_hours: Optional[int] = Field(None, ge=1, le=24 * 365)
    scoring_version: str = Field('deterministic-1', min_length=1, max_length=64)
    account_id: Optional[int] = Field(None, gt=0)
    calculated_at: Optional[datetime] = None


class FeedbackObservationRequest(Input):
    occurred_at: datetime
    window_hours: Optional[int] = Field(None, ge=1, le=24 * 365)
    maturity_status: Literal['observing', 'preliminary', 'mature', 'final'] = 'preliminary'
    metrics: Dict[str, Any]
    source: str = Field('manual', min_length=1, max_length=32)
    source_record_hash: str = Field(min_length=1, max_length=128)
    revision_of_id: Optional[int] = Field(None, gt=0)
    revision_reason: Optional[str] = Field(None, min_length=1, max_length=500)


METRICS = ("impressions", "views", "likes", "favorites", "comments", "shares",
           "followers_gained", "profile_visits")


class MetricsRequest(Input):
    publication_id: int = Field(gt=0)
    snapshot_time: datetime
    impressions: Optional[int] = Field(None, ge=0, le=10**15)
    views: Optional[int] = Field(None, ge=0, le=10**15)
    likes: Optional[int] = Field(None, ge=0, le=10**15)
    favorites: Optional[int] = Field(None, ge=0, le=10**15)
    comments: Optional[int] = Field(None, ge=0, le=10**15)
    shares: Optional[int] = Field(None, ge=0, le=10**15)
    followers_gained: Optional[int] = Field(None, ge=0, le=10**15)
    profile_visits: Optional[int] = Field(None, ge=0, le=10**15)


class BusinessEventRequest(Input):
    account_id: int = Field(gt=0)
    publication_id: Optional[int] = Field(None, gt=0)
    event_key: UUID
    event_type: Literal["consultation", "valid_lead", "order", "refund"]
    event_time: datetime
    amount: Decimal = Field(Decimal(0), ge=0, max_digits=14, decimal_places=2)


class TopicsRequest(Input):
    idea: str = Field(min_length=1, max_length=500)
    objective: Literal["reach", "followers", "leads", "revenue"]
    confirmation_token: Optional[str] = Field(None, min_length=1, max_length=8192)


class PositioningExperimentRetryRequest(Input):
    idea: str = Field(min_length=1, max_length=500)
    objective: Literal["reach", "followers", "leads", "revenue"]
    confirmation_token: str = Field(min_length=1, max_length=8192)


class ReferenceRequest(Input):
    account_id: int = Field(gt=0)
    source_id: str = Field(min_length=1, max_length=128)
    preferences: Preferences


def current_user(authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "请先登录")
    user = get_auth_service().verify_token(authorization[7:])
    if not user or not user.user_id:
        raise HTTPException(401, "登录已失效")
    return user.user_id


def account_owned(db, account_id, user_id, lock=False):
    row = db.execute(text(
        "SELECT * FROM creator_accounts WHERE id=:id AND user_id=:uid"
        + (" FOR UPDATE" if lock else "")
    ), {"id": account_id, "uid": user_id}).mappings().first()
    if not row:
        raise HTTPException(404, "账号不存在")
    return dict(row)


async def _persist_positioning_result(
    *, uid: int, account_id: int, idea: str, confirmation_id: UUID, strategy_version: int,
    conflict_reason: str, expected_objective: Optional[str] = None,
    generate: Optional[Callable[[], Awaitable[dict]]] = None,
) -> dict:
    """Only the first confirmation consumer may supply a validated Node callback.

    Explicit retries omit it and can only use the original staged result.
    """
    binding = (confirmation_id, uid, account_id, experiments.idea_digest(idea))
    generated = await generate() if generate is not None else None

    def store_generated():
        with get_db_session() as db:
            experiments.store_generated_result(db, *binding, generated)

    def persist_staged():
        with get_db_session() as db:
            staged = experiments.load_generated_result(db, *binding)
            if (not isinstance(staged, dict) or staged.get('objective') not in ('reach', 'followers', 'leads', 'revenue')
                    or (expected_objective is not None and staged.get('objective') != expected_objective)):
                raise experiments.ConfirmationError('generated_result_unavailable')
            experiments.create_positioning_experiment(
                db, confirmation_id=confirmation_id, user_id=uid, account_id=account_id,
                strategy_version=strategy_version, idea=idea, conflict_reason=conflict_reason,
                objective=staged['objective'], generated_topics=staged,
            )
        return staged

    if generate is not None:
        try:
            await run_in_threadpool(store_generated)
        except SQLAlchemyError:
            raise HTTPException(503, '生成结果暂存失败，无法恢复，请重新发起选题') from None

    try:
        return await run_in_threadpool(persist_staged)
    except experiments.ConfirmationError:
        raise HTTPException(409, '选题结果不可用或已过期') from None
    except SQLAlchemyError:
        raise HTTPException(503, '实验保存失败，请显式重试保存') from None


def publication_owned(db, publication_id, user_id, account_id=None):
    row = db.execute(text("SELECT * FROM content_publications WHERE id=:id AND user_id=:uid"),
                     {"id": publication_id, "uid": user_id}).mappings().first()
    if not row or (account_id is not None and row["account_id"] != account_id):
        raise HTTPException(404, "发布记录不存在")
    return dict(row)


def utc_time(value, label):
    if value.tzinfo is None:
        raise HTTPException(422, f"{label}需要包含时区")
    value = value.astimezone(timezone.utc)
    if value > datetime.now(timezone.utc):
        raise HTTPException(422, f"{label}不能在未来")
    return value


@creator_router.post("/accounts/{account_id}/topics")
async def create_topics(account_id: int, body: TopicsRequest, uid: int = Depends(current_user), authorization: Optional[str] = Header(None)):
    idea = body.idea.strip()
    if not 1 <= len(idea) <= 500:
        raise HTTPException(422, "想法长度应为 1–500 个字符")
    with get_db_session() as db:
        account = account_owned(db, account_id, uid)
        strategy = db.execute(text("SELECT strategy_version,strategy FROM account_strategies WHERE account_id=:id"), {"id":account_id}).mappings().first()
        version = int(strategy["strategy_version"]) if strategy else 0
        strategy_data = strategy["strategy"] or {} if strategy else {}
        core_values = strategy_data.get("core_values", [])
        if not any((x.get("name") if isinstance(x,dict) else x) for x in core_values):
            raise HTTPException(409, "请先补充账号核心价值")
        platform = account["platform"]
    node_url = os.getenv("CREATOR_AGENT_URL", "http://127.0.0.1:8765/internal/topics")
    secret = os.getenv("CREATOR_SERVICE_SECRET")
    parsed_node_url = httpx.URL(node_url)
    if parsed_node_url.scheme not in ("http","https") or parsed_node_url.host not in ("127.0.0.1","::1","localhost"):
        raise HTTPException(503,"选题服务暂不可用")
    if not secret:
        raise HTTPException(503, "选题服务暂不可用")
    request_body = {"accountId":account_id,"platform":platform,"objective":body.objective,"idea":idea}
    token_data = None
    if body.confirmation_token:
        try:
            token_data = experiments._decode_token(body.confirmation_token)
            consumed = await run_in_threadpool(lambda: _consume_confirmation(uid,account_id,version,idea,body.confirmation_token,token_data,body.objective))
        except experiments.ConfirmationError:
            raise HTTPException(409,"确认已失效，请重新评估") from None
        request_body["confirmedAssessment"] = consumed["assessment"]
    try:
        async with httpx.AsyncClient(timeout=50, follow_redirects=False) as client:
            response = await client.post(node_url, json=request_body, headers={"Authorization":authorization or "", "x-bombo-service-key":secret})
    except httpx.TimeoutException:
        raise HTTPException(504,"选题服务请求超时") from None
    except httpx.HTTPError:
        raise HTTPException(503,"选题服务暂不可用") from None
    if response.status_code == 422:
        raise HTTPException(422,"该想法触及不可覆盖的安全或合规底线")
    if response.status_code >= 500:
        raise HTTPException(response.status_code if response.status_code in (502,503,504) else 502,"选题服务暂不可用")
    try: data=response.json()
    except ValueError: raise HTTPException(502,"选题服务返回无效结果") from None
    if not isinstance(data,dict):
        raise HTTPException(502,"选题服务返回无效结果")
    if response.status_code == 200 and data.get("warning"):
        assessment=data.get("assessment")
        if not _validate_assessment(assessment) or assessment["classification"] != "serious":
            raise HTTPException(502,"选题评估无效")
        if data.get("strategy_version") != version or _current_strategy_version(account_id) != version:
            raise HTTPException(409,"账号策略已更新，请重新评估想法")
        try:
            token=await run_in_threadpool(lambda: _issue_confirmation(uid,account_id,version,idea,assessment,body.objective))
        except Exception:
            raise HTTPException(503,"确认服务暂不可用") from None
        from fastapi.responses import JSONResponse
        return JSONResponse(status_code=409, content={"status":"idea_conflict","assessment":assessment,"confirmation_token":token})
    if response.status_code != 200 or not isinstance(data,dict) or not isinstance(data.get("topics"),dict):
        raise HTTPException(502,"选题服务返回无效结果")
    assessment=data.get("assessment")
    expected_assessment=token_data["assessment"] if body.confirmation_token else assessment
    if not _validate_assessment(expected_assessment) or (not body.confirmation_token and assessment["classification"] not in ("none","adjustable")) or (body.confirmation_token and expected_assessment["classification"] != "serious"):
        raise HTTPException(502,"选题评估无效")
    node_topics=data["topics"]
    if not isinstance(node_topics,dict) or node_topics.get("strategy_version") != version or node_topics.get("account_id") != account_id or node_topics.get("platform") != platform or node_topics.get("objective") != body.objective or not isinstance(node_topics.get("topics"),list) or len(node_topics["topics"]) != 3 or not _validate_topics(node_topics["topics"], bool(body.confirmation_token)):
        raise HTTPException(502,"选题服务返回无效结果")
    result={**node_topics,"topics":node_topics["topics"],"assessment":data["assessment"],"account_id":account_id,"platform":platform,"objective":body.objective,"strategy_version":version}
    if body.confirmation_token:
        if data.get("assessment") != token_data["assessment"]:
            raise HTTPException(502,"选题评估证据无效")
        reason=token_data["conflict_reason"]
        result["conflict_reason"]=reason
        result["assessment"]=token_data["assessment"]
        try:
            persisted = {**result,"assessment":token_data["assessment"]}
            await _persist_positioning_result(uid=uid,account_id=account_id,idea=idea,confirmation_id=UUID(token_data["token_id"]),strategy_version=version,conflict_reason=reason,expected_objective=body.objective,generate=lambda:_return_result(persisted))
        except HTTPException: raise
    with get_db_session() as db:
        batch_id = db.execute(text("""
            INSERT INTO creator_topic_batches(user_id,account_id,strategy_version,idea,objective,assessment,topics)
            VALUES (:uid,:aid,:version,:idea,:objective,CAST(:assessment AS jsonb),CAST(:topics AS jsonb))
            RETURNING id
        """), {"uid":uid,"aid":account_id,"version":version,"idea":idea,"objective":body.objective,
              "assessment":json.dumps(result["assessment"],ensure_ascii=False),
              "topics":json.dumps(result["topics"],ensure_ascii=False)}).scalar_one()
    return {**result,"source_batch_id":batch_id}


def _current_strategy_version(account_id):
    with get_db_session() as db:
        return int(db.execute(text("SELECT strategy_version FROM account_strategies WHERE account_id=:aid"),
                              {"aid": account_id}).scalar() or 0)


def _consume_confirmation(uid, aid, version, idea, token, token_data, objective):
    with get_db_session() as db:
        return experiments.consume_conflict_confirmation(db,token,uid,aid,version,idea,token_data.get("assessment_hash"),token_data.get("conflict_reason"),objective)


@creator_router.post("/accounts/{account_id}/positioning-experiments/retry")
async def retry_positioning_experiment(account_id: int, body: PositioningExperimentRetryRequest,
                                 uid: int = Depends(current_user)):
    idea = body.idea.strip()
    if not 1 <= len(idea) <= 500:
        raise HTTPException(422, "想法长度应为 1–500 个字符")
    try:
        token_data = experiments.validate_conflict_confirmation(
            body.confirmation_token, uid, account_id, _current_strategy_version(account_id), idea,
            objective=body.objective,
        )
        assessment = token_data.get("assessment")
        if (not _validate_assessment(assessment) or assessment["classification"] != "serious"):
            raise experiments.ConfirmationError("confirmation_invalid")
        with get_db_session() as db:
            account_owned(db, account_id, uid)
            confirmation = db.execute(text("""
                SELECT 1 FROM creator_experiment_confirmations
                WHERE token_id=CAST(:token_id AS uuid) AND user_id=:uid AND account_id=:aid
                  AND strategy_version=:version AND idea_hash=:idea_hash AND conflict_reason=:reason
                  AND assessment_hash=:assessment_hash AND consumed_at IS NOT NULL
                  AND expires_at>CURRENT_TIMESTAMP
            """), {"token_id": token_data["token_id"], "uid": uid, "aid": account_id,
                   "version": token_data["strategy_version"], "idea_hash": experiments.idea_digest(idea),
                   "reason": token_data["conflict_reason"], "assessment_hash": token_data["assessment_hash"]}).first()
            if not confirmation:
                raise experiments.ConfirmationError("confirmation_invalid")
        return await _retry_staged_positioning_result(uid, account_id, idea, body.objective, token_data)
    except experiments.ConfirmationError:
        raise HTTPException(409, "选题结果不可用或已过期") from None


async def _retry_staged_positioning_result(uid, account_id, idea, objective, token_data):
    return await _persist_positioning_result(
        uid=uid, account_id=account_id, idea=idea, confirmation_id=UUID(token_data["token_id"]),
        strategy_version=token_data["strategy_version"], conflict_reason=token_data["conflict_reason"],
        expected_objective=objective,
    )


def _issue_confirmation(uid, aid, version, idea, assessment, objective):
    with get_db_session() as db:
        return experiments.issue_conflict_confirmation(db,uid,aid,version,idea,assessment["conflict_reason"],assessment,objective=objective)


async def _return_result(value): return value


def _validate_assessment(value):
    fields = {"classification","conflict","expression_only_adjustment_possible","preserved_intent","expression_adjustments","required_changes","conflict_reason","risks"}
    if not isinstance(value,dict) or set(value) != fields:
        return False
    if value["classification"] not in ("none","adjustable","serious") or not isinstance(value["conflict"],bool) or not isinstance(value["expression_only_adjustment_possible"],bool): return False
    if any(not isinstance(value[k],str) or not value[k].strip() or len(value[k])>500 for k in ("preserved_intent","conflict_reason")): return False
    if any(not isinstance(value[k],list) or any(not isinstance(x,str) or not x.strip() or len(x)>500 for x in value[k]) for k in ("expression_adjustments","required_changes","risks")): return False
    if not value["risks"]: return False
    return ((value["classification"]=="none" and not value["conflict"] and value["expression_only_adjustment_possible"] and not value["required_changes"]) or
            (value["classification"]=="adjustable" and value["conflict"] and value["expression_only_adjustment_possible"] and not value["required_changes"]) or
            (value["classification"]=="serious" and value["conflict"] and not value["expression_only_adjustment_possible"] and bool(value["required_changes"])))


def _validate_topics(topics, confirmed):
    expected = {"title","audience","angle","strategy_reason","variable","hypothesis","risk","risk_level","experiment_type","core_value","references"}
    risk_level, experiment_type = ("high","positioning_test") if confirmed else ("normal","content_test")
    for topic in topics:
        if not isinstance(topic,dict) or set(topic) != expected: return False
        if any(not isinstance(topic[k],str) or not topic[k].strip() or len(topic[k])>500 for k in expected-{"references"}): return False
        if topic["risk_level"] != risk_level or topic["experiment_type"] != experiment_type: return False
        if not isinstance(topic["references"],list): return False
        for ref in topic["references"]:
            if not isinstance(ref,dict) or set(ref)!={"source_id","title","reason"} or any(not isinstance(v,str) or not v.strip() or len(v)>500 for v in ref.values()): return False
    return len({topic["title"].strip() for topic in topics}) == 3


@creator_router.get("/accounts/{account_id}/positioning-experiments")
def list_positioning_experiments(account_id: int, uid: int = Depends(current_user)):
    with get_db_session() as db:
        account_owned(db,account_id,uid)
        rows=db.execute(text("""SELECT id,strategy_version,original_idea,objective,conflict_reason,conflict_assessment,generated_topics,created_at,user_confirmed_at
            FROM creator_experiments
            WHERE account_id=:aid AND user_id=:uid
              AND conflict_assessment->>'classification'='serious'
            ORDER BY created_at DESC,id DESC"""),{"aid":account_id,"uid":uid}).mappings().all()
    return {"experiments":[dict(row) for row in rows]}


async def generate_copywriting_turn(*, idea: str, user_text: str, conversation: list[dict[str, str]],
                                    skill: dict[str, Any] | None, account_strategy: dict[str, Any],
                                    source_topic: dict[str, Any] | None, access_token: str,
                                    strategy_package: dict[str, Any] | None = None) -> dict[str, Any]:
    node_url = os.getenv("CREATOR_AGENT_URL", "http://127.0.0.1:8765/internal/copywriting")
    secret = os.getenv("CREATOR_SERVICE_SECRET")
    parsed = httpx.URL(node_url).copy_with(path='/internal/copywriting', query=None, fragment=None)
    if parsed.scheme not in ("http", "https") or parsed.host not in ("127.0.0.1", "::1", "localhost") or not secret:
        raise HTTPException(status_code=503, detail="文案服务暂不可用")
    request_body = {"idea": idea, "userText": user_text, "conversation": conversation[-40:],
                    "skill": {"name": skill["name"], "instruction": skill["instruction"]} if skill else None,
                    "accountStrategy": account_strategy, "sourceTopic": source_topic}
    if strategy_package is not None:
        # The confirmed strategy package travels with the generation. The Node
        # agent validates the shape of it and turns it into a bounded
        # context; a request without a package keeps the previous body.
        request_body["strategy_package"] = strategy_package
    try:
        async with httpx.AsyncClient(timeout=50, follow_redirects=False, trust_env=False) as client:
            response = await client.post(parsed, json=request_body, headers={
                "Authorization": f"Bearer {access_token}", "x-bombo-service-key": secret})
    except httpx.TimeoutException:
        raise HTTPException(status_code=504, detail="文案服务请求超时") from None
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail="文案服务暂不可用") from None
    if response.status_code != 200:
        status = response.status_code if response.status_code in (422,502,504) else 503
        raise HTTPException(status, '该请求无法生成文案' if status == 422 else '文案服务暂不可用')
    try:
        data = response.json()
    except ValueError:
        raise HTTPException(502, "文案服务返回无效结果") from None
    return data if isinstance(data, dict) else {}


@creator_router.get('/topic-batches/{batch_id}')
def get_topic_batch(batch_id: int, index: int = Query(..., ge=0, le=2), uid: int = Depends(current_user)):
    with get_db_session() as db:
        row = db.execute(text('''
            SELECT b.idea, b.topics FROM creator_topic_batches b
            JOIN creator_accounts a ON a.id=b.account_id AND a.user_id=b.user_id
            WHERE b.id=:bid AND b.user_id=:uid AND a.user_id=:uid
        '''), {'bid': batch_id, 'uid': uid}).mappings().first()
        cards = row['topics'] if row and isinstance(row['topics'], list) else None
        if cards is None or index >= len(cards) or not isinstance(cards[index], dict):
            raise HTTPException(404, '已保存选题不存在')
        return {'idea': row['idea'], 'topic': dict(cards[index])}


@creator_router.post("/writing-sessions")
def create_writing_session(body: WritingSessionCreateRequest, uid: int = Depends(current_user)):
    source_count = sum(x is not None for x in (body.source_batch_id, body.source_experiment_id))
    if source_count != int(body.source_topic_index is not None):
        raise HTTPException(422, "选题来源参数无效")
    with get_db_session() as db:
        account_owned(db, body.account_id, uid)
        source_topic = None
        if body.source_batch_id is not None:
            batch = db.execute(text("SELECT topics FROM creator_topic_batches WHERE id=:id AND user_id=:uid AND account_id=:aid"),
                               {"id":body.source_batch_id,"uid":uid,"aid":body.account_id}).mappings().first()
            cards = batch["topics"] if batch and isinstance(batch["topics"],list) else None
            if cards is None or body.source_topic_index >= len(cards) or not isinstance(cards[body.source_topic_index],dict):
                raise HTTPException(404,"已保存选题不存在")
            source_topic = cards[body.source_topic_index]
        if body.source_experiment_id is not None:
            experiment = db.execute(text("""
                SELECT generated_topics FROM creator_experiments
                WHERE id=:eid AND account_id=:aid AND user_id=:uid
                  AND conflict_assessment->>'classification'='serious'
            """), {"eid": body.source_experiment_id, "aid": body.account_id, "uid": uid}).mappings().first()
            topics = experiment["generated_topics"].get("topics") if experiment and isinstance(experiment["generated_topics"], dict) else None
            if not isinstance(topics, list) or body.source_topic_index >= len(topics) or not isinstance(topics[body.source_topic_index], dict):
                raise HTTPException(404, "已保存选题不存在")
            source_topic = topics[body.source_topic_index]
        session = copywriting.create_draft_session(
            db, user_id=uid, account_id=body.account_id, idea=body.idea.strip(), skill_id=body.skill_id,
            source_batch_id=body.source_batch_id, source_experiment_id=body.source_experiment_id,
            source_topic_index=body.source_topic_index, source_topic=source_topic,
        )
    return {"session": session}


@creator_router.get("/writing-sessions")
def list_writing_sessions(account_id: Optional[int] = Query(None, gt=0), uid: int = Depends(current_user)):
    with get_db_session() as db:
        if account_id is not None:
            account_owned(db, account_id, uid)
        sessions = copywriting.list_draft_sessions(db, user_id=uid, account_id=account_id)
    return {"sessions": sessions}


@creator_router.get("/writing-sessions/{session_id}")
def get_writing_session(session_id: int, uid: int = Depends(current_user)):
    with get_db_session() as db:
        data = copywriting.get_draft_session(db, user_id=uid, session_id=session_id)
        account_owned(db, data["session"]["account_id"], uid)
    return data


@creator_router.post("/writing-sessions/{session_id}/turns")
async def create_writing_turn(session_id: int, body: WritingTurnRequest, uid: int = Depends(current_user),
                              authorization: Optional[str] = Header(None)):
    if not authorization or not authorization.startswith("Bearer ") or not authorization[7:].strip():
        raise HTTPException(401, "需要有效登录令牌")
    access_token = authorization[7:].strip()
    with get_db_session() as db:
        session = db.execute(text('''
            SELECT account_id,idea,skill_snapshot,source_topic FROM creator_draft_sessions
            WHERE id=:sid AND user_id=:uid
        '''), {'sid':session_id, 'uid':uid}).mappings().first()
        if not session:
            raise HTTPException(404, '文案会话不存在')
        account_owned(db, session['account_id'], uid)
        # T10.6.6 the strategy of this generation. The gate opens before the
        # turn is claimed and long before the Node agent is called: an
        # unconfirmed, a tampered and a foreign strategy never reaches a
        # model, and a refused generation leaves no turn behind.
        generation_strategy = _resolve_generation_strategy(
            db, uid=uid, account_id=session['account_id'], session_id=session_id, body=body)
        turn, claimed, reply = copywriting.create_turn_claim(db, user_id=uid, session_id=session_id,
                                                              client_turn_id=body.client_turn_id, message=body.text.strip())
        if not claimed:
            if turn["text"] != body.text.strip():
                raise HTTPException(409, "请求 ID 已用于其他内容")
            if reply:
                return {"message": reply, "replayed": True}
            if turn['state'] in ('failed', 'cancelled'):
                raise HTTPException(409, '该轮创作已失败，请重新发起')
            raise HTTPException(409, "该轮创作仍在处理中，请刷新查看状态")
        skill = session["skill_snapshot"]
        strategy_row = db.execute(text("SELECT strategy FROM account_strategies WHERE account_id=:aid"), {"aid": session["account_id"]}).scalar_one_or_none()
        strategy = strategy_row or {}
        conversation = copywriting.conversation_window(db, uid, session_id)
        idea, source_topic = session["idea"], session["source_topic"]
    try:
        result = await generate_copywriting_turn(idea=idea, user_text=body.text, conversation=conversation,
                                                skill=skill, account_strategy=strategy, source_topic=source_topic,
                                                access_token=access_token,
                                                strategy_package=(generation_strategy['package']
                                                                  if generation_strategy else None))
        if not copywriting.valid_draft(result):
            raise HTTPException(502, "文案服务返回无效结果")
        import json
        reply_text = json.dumps(result, ensure_ascii=False)
        with get_db_session() as db:
            message = copywriting.complete_turn(db, user_id=uid, session_id=session_id,
                                                turn_id=turn["id"], reply=reply_text)
            if generation_strategy is not None:
                # T10.6.6 the generation context of this generation. The row
                # is written in the transaction of the completed turn: a
                # generation that failed, timed out or was cancelled writes
                # nothing at all.
                feedback_learning.append_strategy_generation_context(
                    db, user_id=uid, account_id=session['account_id'],
                    package=generation_strategy['package'],
                    draft_session_id=session_id,
                    input_digest=feedback_learning.generation_input_digest(
                        fingerprint=generation_strategy['fingerprint'],
                        draft_session_id=session_id, turn_id=turn['id'],
                        idea=idea, user_text=body.text))
        return {"message": message}
    except (Exception, asyncio.CancelledError) as exc:
        with get_db_session() as db:
            copywriting.fail_turn(db, user_id=uid, session_id=session_id, turn_id=turn['id'],
                                  cancelled=isinstance(exc, asyncio.CancelledError))
        if isinstance(exc, (HTTPException, asyncio.CancelledError)):
            raise
        raise HTTPException(502, "文案生成失败，请调整要求后使用新的请求重试") from None


@creator_router.post("/writing-sessions/{session_id}/accept")
def accept_writing_message(session_id: int, body: WritingAcceptRequest, uid: int = Depends(current_user)):
    with get_db_session() as db:
        account = db.execute(text("SELECT account_id FROM creator_draft_sessions WHERE id=:sid AND user_id=:uid"),
                             {"sid": session_id, "uid": uid}).mappings().first()
        if account is None:
            raise HTTPException(404, "文案会话不存在")
        account_owned(db, account["account_id"], uid)
        result = copywriting.accept_agent_message(db, user_id=uid, session_id=session_id, message_id=body.agent_message_id)
    return result


class WritingVersionRequest(BaseModel):
    model_config = ConfigDict(extra='forbid')
    expected_parent_version_id: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=20000)
    hashtags: list[str] = Field(max_length=20)


def _owned_draft(db, session_id, uid):
    account_id = db.execute(text('''
        SELECT account_id FROM creator_draft_sessions WHERE id=:sid AND user_id=:uid
    '''), {'sid': session_id, 'uid': uid}).scalar_one_or_none()
    if account_id is None:
        raise HTTPException(404, '文案会话不存在')
    account_owned(db, account_id, uid)


@creator_router.get('/writing-sessions/{session_id}/versions')
def list_writing_versions(session_id: int, uid: int = Depends(current_user)):
    with get_db_session() as db:
        _owned_draft(db, session_id, uid)
        return {'versions': copywriting.draft_versions(db, uid, session_id)}


@creator_router.get('/writing-sessions/{session_id}/versions/{version_id}')
def get_writing_version(session_id: int, version_id: int, uid: int = Depends(current_user)):
    with get_db_session() as db:
        _owned_draft(db, session_id, uid)
        versions = copywriting.draft_versions(db, uid, session_id, version_id)
        if not versions:
            raise HTTPException(404, '文案版本不存在')
        return {'version': versions[0]}


@creator_router.post('/writing-sessions/{session_id}/versions')
def save_writing_version(session_id: int, body: WritingVersionRequest, uid: int = Depends(current_user)):
    content = body.model_dump(exclude={'expected_parent_version_id'})
    if not copywriting.valid_draft(content):
        raise HTTPException(422, '请检查标题、正文和话题内容')
    with get_db_session() as db:
        _owned_draft(db, session_id, uid)
        version = copywriting.save_draft_version(db, user_id=uid, session_id=session_id,
            expected_parent_id=body.expected_parent_version_id, **content)
        return {'version': version}


@creator_router.get("/writing-skills")
def list_writing_skills(uid: int = Depends(current_user)):
    with get_db_session() as db:
        skills = copywriting.list_skills(db, uid)
    return {"skills": skills}


@creator_router.post("/writing-skills")
def create_writing_skill(body: WritingSkillCreateRequest, uid: int = Depends(current_user)):
    try:
        with get_db_session() as db:
            skill = copywriting.create_private_skill(db, uid, **body.model_dump())
        return {"skill": skill}
    except IntegrityError:
        raise HTTPException(409, "已存在同名 Skill")


@creator_router.put("/writing-skills/{skill_id}")
def update_writing_skill(skill_id: int, body: WritingSkillUpdateRequest, uid: int = Depends(current_user)):
    try:
        with get_db_session() as db:
            skill = copywriting.update_private_skill(
                db, uid, skill_id, **body.model_dump(exclude={"expected_version"}),
                expected_version=body.expected_version,
            )
        return {"skill": skill}
    except IntegrityError:
        raise HTTPException(409, "已存在同名 Skill")


@creator_router.post("/writing-skills/{skill_id}/archive")
def archive_writing_skill(skill_id: int, uid: int = Depends(current_user)):
    with get_db_session() as db:
        skill = copywriting.archive_private_skill(db, uid, skill_id)
    return {"skill": skill}


@creator_router.get("/accounts")
def list_accounts(uid: int = Depends(current_user)):
    with get_db_session() as db:
        rows = db.execute(text("SELECT * FROM creator_accounts WHERE user_id=:uid ORDER BY id"),
                          {"uid": uid}).mappings().all()
    return {"accounts": [dict(r) for r in rows]}


@creator_router.post("/accounts")
def create_account(body: AccountCreateRequest, uid: int = Depends(current_user)):
    try:
        with get_db_session() as db:
            row = db.execute(text("""
                INSERT INTO creator_accounts(user_id,platform,platform_account_id,display_name,profile_url)
                VALUES (:uid,:platform,:platform_account_id,:display_name,:profile_url) RETURNING *
            """), {"uid": uid, **body.model_dump(mode="json")}).mappings().one()
        return {"account": dict(row)}
    except IntegrityError:
        raise HTTPException(409, "账号已登记，请选择已有账号")


@creator_router.get("/accounts/{account_id}/strategy")
def get_strategy(account_id: int, uid: int = Depends(current_user)):
    with get_db_session() as db:
        account = account_owned(db, account_id, uid)
        row = db.execute(text("SELECT * FROM account_strategies WHERE account_id=:id"),
                         {"id": account_id}).mappings().first()
    return {"account": account, "strategy": {**(row["strategy"] if row else {}),
            "strategy_version": row["strategy_version"] if row else 0}}


@creator_router.put("/accounts/{account_id}/strategy")
def save_strategy(account_id: int, body: StrategyRequest, uid: int = Depends(current_user)):
    strategy = body.model_dump(exclude={"expected_version"})
    with get_db_session() as db:
        account_owned(db, account_id, uid, lock=True)
        version = db.execute(text("SELECT strategy_version FROM account_strategies WHERE account_id=:id"),
                             {"id": account_id}).scalar() or 0
        if version != body.expected_version:
            raise HTTPException(409, "策略已在其他页面更新，请刷新后保存")
        version += 1
        params = {"id": account_id, "v": version, "s": json.dumps(strategy, ensure_ascii=False)}
        db.execute(text("""
            INSERT INTO account_strategies(account_id,strategy_version,strategy)
            VALUES (:id,:v,CAST(:s AS jsonb)) ON CONFLICT(account_id) DO UPDATE SET
            strategy_version=EXCLUDED.strategy_version,strategy=EXCLUDED.strategy,updated_at=CURRENT_TIMESTAMP
        """), params)
        db.execute(text("INSERT INTO account_strategy_versions(account_id,strategy_version,strategy) "
                        "VALUES (:id,:v,CAST(:s AS jsonb))"), params)
    return {"strategy": {**strategy, "strategy_version": version}}


@creator_router.get("/accounts/{account_id}/strategy-history")
def strategy_history(account_id: int, uid: int = Depends(current_user)):
    with get_db_session() as db:
        account_owned(db, account_id, uid)
        rows = db.execute(text("SELECT strategy_version,strategy,created_at FROM account_strategy_versions "
                               "WHERE account_id=:id ORDER BY strategy_version DESC LIMIT 100"),
                          {"id": account_id}).mappings().all()
    return {"versions": [dict(r) for r in rows]}


@creator_router.get("/accounts/{account_id}/policy-snapshots")
def list_policy_snapshots(account_id: int, uid: int = Depends(current_user)):
    with get_db_session() as db:
        account_owned(db, account_id, uid)
        rows = db.execute(text("""
            SELECT * FROM creator_policy_snapshots
            WHERE user_id=:uid AND account_id=:aid
            ORDER BY created_at ASC, id ASC
        """), {"uid": uid, "aid": account_id}).mappings().all()
    return {"snapshots": [dict(row) for row in rows]}


@creator_router.get("/accounts/{account_id}/policy-snapshots/active")
def get_active_policy_snapshot_api(account_id: int, uid: int = Depends(current_user)):
    with get_db_session() as db:
        account_owned(db, account_id, uid)
        snapshot = feedback_learning.get_active_policy_snapshot(
            db, user_id=uid, account_id=account_id)
    return {"snapshot": snapshot}


@creator_router.post("/accounts/{account_id}/policy-snapshots/{snapshot_id}/rollback")
def rollback_policy_snapshot_api(account_id: int, snapshot_id: int,
                                 uid: int = Depends(current_user)):
    with get_db_session() as db:
        account_owned(db, account_id, uid, lock=True)
        try:
            snapshot = feedback_learning.rollback_policy_snapshot(
                db, user_id=uid, account_id=account_id, snapshot_id=snapshot_id)
        except ValueError as error:
            if str(error) in {
                'account ownership does not match user/account',
                'snapshot ownership does not match user/account',
            }:
                raise HTTPException(404, '策略快照不存在') from None
            raise
    return {"snapshot": snapshot}


# ── Task 10.5.4: authenticated account case retrieval API ────────────────────
#
# The route owns the request contract only: the login, the account ownership,
# the parameter limits, the JSON parameters and the error mapping. The case
# roles, the character budget and the evidence come from the service
# (creator_feedback_learning.retrieve_account_case_package), so the API never
# re-implements the selection rules.


def _case_json_object(raw: str, name: str) -> dict:
    """Parse a JSON object that the caller sends as one query string."""
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        raise HTTPException(422, f"{name} 需要是 JSON 对象字符串") from None
    if not isinstance(value, dict):
        raise HTTPException(422, f"{name} 需要是 JSON 对象字符串")
    return value


def _case_objective_mapping(raw: Optional[str]) -> Optional[dict]:
    """Parse the objective weights: {metric_name: non-negative weight}."""
    if raw is None or not raw.strip():
        return None
    mapping = _case_json_object(raw, "objective_mapping")
    for metric, weight in mapping.items():
        if not isinstance(metric, str) or not metric:
            raise HTTPException(422, "objective_mapping 的指标名必须是非空字符串") from None
        if (isinstance(weight, bool) or not isinstance(weight, (int, float))
                or not math.isfinite(weight) or weight < 0):
            raise HTTPException(422, "objective_mapping 的权重必须是不小于 0 的有限数字") from None
    return mapping


def _case_role_policy(raw: Optional[str]) -> dict:
    """The role policy is a product decision, so the caller has to provide it."""
    if raw is None or not raw.strip():
        raise HTTPException(422, "需要提供角色策略 role_policy（正向与对照的阈值）") from None
    return _case_json_object(raw, "role_policy")


def _case_role_count_ranges(positive_min: int, positive_max: int,
                            contrast_min: int, contrast_max: int,
                            edit_pair_min: int, edit_pair_max: int) -> None:
    """The role count ranges of the caller; a minimum above its maximum is
    refused instead of being silently corrected."""
    if positive_min > positive_max:
        raise HTTPException(422, "角色数量区间无效：正向案例最低数量不能高于最高数量")
    if contrast_min > contrast_max:
        raise HTTPException(422, "角色数量区间无效：对照案例最低数量不能高于最高数量")
    if edit_pair_min > edit_pair_max:
        raise HTTPException(422, "角色数量区间无效：修改对最低数量不能高于最高数量")


def _case_retrieval_error_detail(error: ValueError) -> str:
    """Map a service validation error to a controlled 422 message.

    The internal message is never returned as is: only the parameter it names
    is exposed, never a stack, a SQL text or a credential.
    """
    message = str(error)
    if message.startswith("role_policy is missing "):
        return f"角色策略缺少字段 {message.split('role_policy is missing ', 1)[1]}"
    if message.startswith("role_policy"):
        return "角色策略无效：请检查必填字段与阈值取值范围"
    if "max_chars" in message:
        return "字符预算无效：请检查 max_chars 的取值范围"
    if "minimum must not exceed" in message:
        return "角色数量区间无效：最低数量不能高于最高数量"
    return "检索参数无效"


@creator_router.get("/accounts/{account_id}/case-retrieval")
def retrieve_cases_for_account(
    account_id: int,
    uid: int = Depends(current_user),
    objective_mapping: Optional[str] = None,
    max_chars: int = Query(4000, ge=1, le=feedback_learning.MAX_CASE_CONTEXT_CHARS),
    publication_limit: int = Query(20, ge=1, le=feedback_learning.MAX_PUBLICATION_LIMIT),
    edit_pair_limit: int = Query(10, ge=1, le=feedback_learning.MAX_EDIT_PAIR_LIMIT),
    retrieval_limit: int = Query(10, ge=1, le=feedback_learning.MAX_RETRIEVAL_LIMIT),
    positive_min: int = Query(2, ge=1, le=5),
    positive_max: int = Query(3, ge=1, le=5),
    contrast_min: int = Query(1, ge=0, le=5),
    contrast_max: int = Query(2, ge=0, le=5),
    edit_pair_min: int = Query(1, ge=0, le=5),
    edit_pair_max: int = Query(2, ge=0, le=5),
    role_policy: Optional[str] = None,
    target_text: Optional[str] = Query(None, max_length=2000),
):
    """Return the account's own cases, classified into the three model roles.

    The result is the service package: positive_cases, contrast_cases,
    edit_pairs, evidence and limitations. It never carries the user id, the
    account id, a token, an API key or an internal error text.

    retrieval_limit is the total number of cases the three roles return
    together. It is applied after the role classification, so it can never
    starve a role: the role minimums decide which cases are picked, and the
    limit only caps how many of them are returned.

    target_text is the goal of the current generation. It is the text the
    deterministic keyword similarity compares the cases with; without it the
    goal of the account itself is used, and without a goal the similarity stays
    missing instead of being invented.
    """
    mapping = _case_objective_mapping(objective_mapping)
    policy = _case_role_policy(role_policy)
    if positive_min > positive_max:
        raise HTTPException(422, "角色数量区间无效：正向案例最低数量不能高于最高数量")
    if contrast_min > contrast_max:
        raise HTTPException(422, "角色数量区间无效：对照案例最低数量不能高于最高数量")
    if edit_pair_min > edit_pair_max:
        raise HTTPException(422, "角色数量区间无效：修改对最低数量不能高于最高数量")

    with get_db_session() as db:
        account_owned(db, account_id, uid)
        try:
            target = (target_text or '').strip() or None
            target_source = 'explicit_target'
            if target is None:
                target = feedback_learning.account_goal_target_text(
                    db, user_id=uid, account_id=account_id)
                target_source = 'account_goal' if target else 'none'
            package = feedback_learning.retrieve_account_case_package(
                db, user_id=uid, account_id=account_id,
                objective_mapping=mapping,
                publication_limit=publication_limit,
                edit_pair_limit=edit_pair_limit,
                retrieval_limit=retrieval_limit,
                role_policy=policy,
                max_chars=max_chars,
                positive_min=positive_min, positive_max=positive_max,
                contrast_min=contrast_min, contrast_max=contrast_max,
                edit_pair_min=edit_pair_min, edit_pair_max=edit_pair_max,
                target_text=target)
            # The provenance of the target stays visible in the evidence; a
            # target without readable words keeps the similarity missing.
            package['evidence']['retrieval']['target_source'] = target_source
        except HTTPException:
            raise
        except ValueError as error:
            raise HTTPException(422, _case_retrieval_error_detail(error)) from None
        except Exception:
            # A database error or any other internal failure answers with a
            # fixed message: the SQL text, the stack and the credentials stay
            # inside the server.
            raise HTTPException(500, "案例检索失败，请稍后重试") from None
    return package


# The query parameters of the strategy preview. The list is the allowlist of
# the endpoint: a parameter outside it is refused, so a browser can never
# confirm a strategy through the preview (the confirmation is a separate
# step, T10.6.4).
_STRATEGY_PREVIEW_QUERY_PARAMS = (
    'reference_time', 'objective_mapping', 'role_policy', 'max_chars',
    'publication_limit', 'edit_pair_limit', 'retrieval_limit',
    'positive_min', 'positive_max', 'contrast_min', 'contrast_max',
    'edit_pair_min', 'edit_pair_max', 'target_text', 'draft_session_id',
    'objective', 'experiment_hypothesis', 'hard_constraints',
)


def _case_hard_constraints(raw: Optional[str]) -> Optional[list]:
    """The hard constraints of the caller: a JSON list of strings."""
    if raw is None or not raw.strip():
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        raise HTTPException(422, "hard_constraints 需要是 JSON 数组字符串") from None
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise HTTPException(422, "hard_constraints 需要是 JSON 数组字符串") from None
    return value


@creator_router.get("/accounts/{account_id}/strategy-preview")
def preview_account_strategy(
    account_id: int,
    request: Request,
    uid: int = Depends(current_user),
    reference_time: Optional[datetime] = None,
    objective_mapping: Optional[str] = None,
    role_policy: Optional[str] = None,
    max_chars: int = Query(4000, ge=1, le=feedback_learning.MAX_CASE_CONTEXT_CHARS),
    publication_limit: int = Query(20, ge=1, le=feedback_learning.MAX_PUBLICATION_LIMIT),
    edit_pair_limit: int = Query(10, ge=1, le=feedback_learning.MAX_EDIT_PAIR_LIMIT),
    retrieval_limit: int = Query(10, ge=1, le=feedback_learning.MAX_RETRIEVAL_LIMIT),
    positive_min: int = Query(1, ge=1, le=5),
    positive_max: int = Query(3, ge=1, le=5),
    contrast_min: int = Query(1, ge=0, le=5),
    contrast_max: int = Query(2, ge=0, le=5),
    edit_pair_min: int = Query(1, ge=0, le=5),
    edit_pair_max: int = Query(2, ge=0, le=5),
    target_text: Optional[str] = Query(None, max_length=2000),
    draft_session_id: Optional[int] = Query(None, gt=0),
    objective: Optional[str] = Query(None, max_length=500),
    experiment_hypothesis: Optional[str] = Query(None, max_length=1000),
    hard_constraints: Optional[str] = Query(None, max_length=2000),
):
    """Preview the strategy of one account before anything is generated.

    The preview is a pure read: it returns the strategy package, the evidence
    of the read, the explicit limitations and the confirmation state. It calls
    no model, it calls no Node agent, it writes nothing and it stores no
    generation result: the confirmation of the strategy and the generation
    itself are later, separate steps.

    The account must belong to the caller; an account of another user is
    answered like an account that does not exist, so the preview never
    reveals whether it exists. A draft_session_id must belong to the same
    user and the same account.

    reference_time is the moment of the read: the decision moment and the
    observation watermark of the package are both derived from it, so a
    historical preview is one consistent read.

    The endpoint accepts no confirmation parameter: a parameter outside the
    allowlist is refused instead of being read.
    """
    unknown = sorted(set(request.query_params.keys())
                     - set(_STRATEGY_PREVIEW_QUERY_PARAMS))
    if unknown:
        # The preview is not a confirmation: an unknown parameter (a
        # confirmation flag, a confirmation token) never reaches the service.
        raise HTTPException(422, f"不支持的参数：{unknown[0]}")
    mapping = _case_objective_mapping(objective_mapping)
    policy = _case_role_policy(role_policy)
    constraints = _case_hard_constraints(hard_constraints)
    _case_role_count_ranges(positive_min, positive_max,
                            contrast_min, contrast_max,
                            edit_pair_min, edit_pair_max)

    with get_db_session() as db:
        account_owned(db, account_id, uid)
        if draft_session_id is not None and not feedback_learning.draft_session_owned(
                db, user_id=uid, account_id=account_id,
                draft_session_id=draft_session_id):
            raise HTTPException(404, "文案会话不存在")
        # The reference moment is read once: the decision moment and the
        # observation watermark of the package both derive from it.
        cutoff = utc_time(reference_time, "参考时刻") if reference_time is not None else None
        try:
            target = (target_text or '').strip() or None
            target_source = 'explicit_target'
            if target is None:
                target = feedback_learning.account_goal_target_text(
                    db, user_id=uid, account_id=account_id)
                target_source = 'account_goal' if target else 'none'
            preview = feedback_learning.build_strategy_preview(
                db, user_id=uid, account_id=account_id,
                reference_time=cutoff,
                objective_mapping=mapping,
                role_policy=policy,
                max_chars=max_chars,
                publication_limit=publication_limit,
                edit_pair_limit=edit_pair_limit,
                retrieval_limit=retrieval_limit,
                positive_min=positive_min, positive_max=positive_max,
                contrast_min=contrast_min, contrast_max=contrast_max,
                edit_pair_min=edit_pair_min, edit_pair_max=edit_pair_max,
                target_text=target,
                objective=objective,
                experiment_hypothesis=experiment_hypothesis,
                hard_constraints=constraints)
            # The provenance of the target stays visible in the evidence; a
            # target without readable words keeps the similarity missing.
            preview['evidence']['retrieval']['target_source'] = target_source
        except HTTPException:
            raise
        except ValueError as error:
            raise HTTPException(422, _case_retrieval_error_detail(error)) from None
        except Exception:
            # A database error or any other internal failure answers with a
            # fixed message: the SQL text, the stack and the credentials stay
            # inside the server.
            raise HTTPException(500, "策略预览失败，请稍后重试") from None
    return preview


class StrategyConfirmationRequest(Input, StrategyPackageFields):
    """The explicit confirmation of one strategy package.

    The body carries the fingerprint of the confirmed package and the very
    inputs of that package, so the server can recompute the fingerprint and
    compare it with the one the client sends. A confirmation flag is not
    part of the model: the model forbids extra fields, so a browser sent
    "confirmed": true is refused with 422 and never reaches the service.
    """
    fingerprint: str = Field(min_length=16, max_length=128)
    draft_session_id: Optional[int] = Field(None, gt=0)
    policy_snapshot_id: Optional[int] = Field(None, gt=0)
    # The role policy is the one field a confirmation cannot do without: it
    # carries the product decision of the positive and the contrast roles.
    role_policy: str = Field(min_length=1, max_length=2000)


def _strategy_confirmation_inputs(body: StrategyConfirmationRequest | WritingTurnRequest) -> dict:
    """The parsed strategy inputs of one confirmation or generation request.

    The parsed values are the ones the fingerprint is computed from, so the
    confirmation always describes the same strategy the preview showed and
    the generation always rebuilds the strategy that was confirmed.
    """
    return {
        'role_policy': _case_role_policy(body.role_policy),
        'objective_mapping': _case_objective_mapping(body.objective_mapping),
        'hard_constraints': _case_hard_constraints(body.hard_constraints),
        'positive_min': body.positive_min,
        'positive_max': body.positive_max,
        'contrast_min': body.contrast_min,
        'contrast_max': body.contrast_max,
        'edit_pair_min': body.edit_pair_min,
        'edit_pair_max': body.edit_pair_max,
        'max_chars': body.max_chars,
        'publication_limit': body.publication_limit,
        'edit_pair_limit': body.edit_pair_limit,
        'retrieval_limit': body.retrieval_limit,
    }


def _strategy_turn_requested(body: WritingTurnRequest) -> bool:
    """Whether this generation request carries a strategy package.

    The fingerprint is the switch: a request without one runs without a
    strategy package, exactly as it did before T10.6.6. A request that
    carries strategy parameters without the fingerprint of a confirmed
    package is refused: a strategy nobody confirmed must never reach a
    model.

    Only a parameter that differs from its default counts: a client that
    sends the default values of the fields it does not use is not a
    strategy request.
    """
    if body.strategy_package_fingerprint is not None:
        return True
    defaults = StrategyPackageFields.model_fields
    meaningful = {name for name in (body.model_fields_set & STRATEGY_INPUT_FIELDS)
                  if getattr(body, name) != defaults[name].default}
    if meaningful:
        raise HTTPException(422, "生成策略参数必须同时携带 strategy_package_fingerprint")
    return False


def _resolve_generation_strategy(db, *, uid: int, account_id: int, session_id: int,
                                 body: WritingTurnRequest) -> dict | None:
    """Open the strategy gate of one generation.

    Returns None for a request without a strategy package. For a request with
    one the service rebuilds the package from the inputs of the request,
    recomputes the fingerprint and opens the confirmation gate of T10.6.4.

    Every failure - an unusable role policy, a fingerprint that does not
    describe the request, a missing, a stale, an expired or a foreign
    confirmation - is refused here, before the Node agent is called, so no
    model ever sees an unconfirmed strategy.
    """
    if not _strategy_turn_requested(body):
        return None
    _case_role_count_ranges(body.positive_min, body.positive_max,
                            body.contrast_min, body.contrast_max,
                            body.edit_pair_min, body.edit_pair_max)
    inputs = _strategy_confirmation_inputs(body)
    # The reference moment is the moment of the confirmed read: the client
    # sends back the decision moment of its preview.
    cutoff = utc_time(body.reference_time, "参考时刻") if body.reference_time is not None else None
    try:
        target = (body.target_text or '').strip() or None
        if target is None:
            target = feedback_learning.account_goal_target_text(
                db, user_id=uid, account_id=account_id)
        return feedback_learning.resolve_confirmed_strategy(
            db, user_id=uid, account_id=account_id,
            fingerprint=body.strategy_package_fingerprint,
            draft_session_id=session_id,
            reference_time=cutoff,
            target_text=target,
            objective=body.objective,
            experiment_hypothesis=body.experiment_hypothesis,
            **inputs)
    except feedback_learning.StrategyConfirmationError as error:
        # The fixed code and the fixed message of the failure: the expected
        # fingerprint, the snapshot and the session never leave here.
        raise HTTPException(409, {'code': error.code,
                                  'message': error.message}) from None
    except ValueError as error:
        raise HTTPException(422, _case_retrieval_error_detail(error)) from None


def _strategy_confirmation_payload(record: dict) -> dict:
    """The public shape of one confirmation record.

    The record names the binding of the caller (the policy snapshot, the
    draft session) and the digest of the confirmed strategy. It never
    carries the user id, the internals of the service or a secret.
    """
    def moment(value):
        return value.isoformat() if isinstance(value, datetime) else value

    return {
        'id': record.get('id'),
        'policy_snapshot_id': record.get('policy_snapshot_id'),
        'draft_session_id': record.get('draft_session_id'),
        'fingerprint': record.get('fingerprint'),
        'confirmed_at': moment(record.get('confirmed_at')),
        'expires_at': moment(record.get('expires_at')),
        'schema_version': feedback_learning.STRATEGY_CONFIRMATION_SCHEMA_VERSION,
    }


@creator_router.post("/accounts/{account_id}/strategy-confirmation")
def confirm_account_strategy(account_id: int, body: StrategyConfirmationRequest,
                             uid: int = Depends(current_user)):
    """Record the explicit confirmation of one strategy package.

    The confirmation is a server side fact: the body carries the fingerprint
    of the confirmed package and the inputs of that package, and the server
    recomputes the fingerprint and compares it. A "confirmed": true flag is
    not part of the body model and is refused with 422.

    The record binds the confirmation to the caller, the account, the draft
    session (when there is one) and the active policy snapshot. Repeating the
    same confirmation returns the same record: the write is idempotent.

    The endpoint calls no model, it calls no Node agent and it writes no
    generation context: the generation context of T10.6.2 belongs to the
    generation itself.
    """
    _case_role_count_ranges(body.positive_min, body.positive_max,
                            body.contrast_min, body.contrast_max,
                            body.edit_pair_min, body.edit_pair_max)
    inputs = _strategy_confirmation_inputs(body)
    with get_db_session() as db:
        account_owned(db, account_id, uid)
        if body.draft_session_id is not None and not feedback_learning.draft_session_owned(
                db, user_id=uid, account_id=account_id,
                draft_session_id=body.draft_session_id):
            raise HTTPException(404, "文案会话不存在")
        # The reference moment is the moment of the confirmed read: the
        # client sends back the decision moment of its preview.
        cutoff = utc_time(body.reference_time, "参考时刻") if body.reference_time is not None else None
        try:
            target = (body.target_text or '').strip() or None
            if target is None:
                target = feedback_learning.account_goal_target_text(
                    db, user_id=uid, account_id=account_id)
            record = feedback_learning.confirm_strategy_package(
                db, user_id=uid, account_id=account_id,
                fingerprint=body.fingerprint,
                draft_session_id=body.draft_session_id,
                policy_snapshot_id=body.policy_snapshot_id,
                target_text=target,
                objective=body.objective,
                experiment_hypothesis=body.experiment_hypothesis,
                reference_time=cutoff,
                **inputs)
        except feedback_learning.StrategyConfirmationError as error:
            # The fixed code and the fixed message of the failure: the
            # expected fingerprint, snapshot or session never leaves here.
            raise HTTPException(409, {'code': error.code,
                                      'message': error.message}) from None
        except ValueError as error:
            raise HTTPException(422, _case_retrieval_error_detail(error)) from None
        except Exception:
            # A database error or any other internal failure answers with a
            # fixed message: the SQL text, the stack and the credentials stay
            # inside the server.
            raise HTTPException(500, "策略确认失败，请稍后重试") from None
    return {
        'confirmed': True,
        'confirmation': _strategy_confirmation_payload(record),
        'message': '策略已确认，可以开始生成。',
        'schema_version': feedback_learning.STRATEGY_CONFIRMATION_SCHEMA_VERSION,
    }


@creator_router.post("/accounts/{account_id}/strategy-confirmation/verify")
def verify_account_strategy_confirmation(account_id: int,
                                         body: StrategyConfirmationRequest,
                                         uid: int = Depends(current_user)):
    """The confirmation state of one strategy package.

    The endpoint answers whether the caller confirmed exactly this strategy:
    it looks the confirmation up in the server side table and compares the
    fingerprint of the record with the fingerprint the server recomputes
    from the request inputs. It never trusts a browser flag and it never
    writes anything.

    The answer is a state, not an error: a missing, a stale and an expired
    confirmation are all 200 with confirmed false and the fixed code of the
    failure.
    """
    _case_role_count_ranges(body.positive_min, body.positive_max,
                            body.contrast_min, body.contrast_max,
                            body.edit_pair_min, body.edit_pair_max)
    inputs = _strategy_confirmation_inputs(body)
    with get_db_session() as db:
        account_owned(db, account_id, uid)
        if body.draft_session_id is not None and not feedback_learning.draft_session_owned(
                db, user_id=uid, account_id=account_id,
                draft_session_id=body.draft_session_id):
            raise HTTPException(404, "文案会话不存在")
        cutoff = utc_time(body.reference_time, "参考时刻") if body.reference_time is not None else None
        try:
            target = (body.target_text or '').strip() or None
            if target is None:
                target = feedback_learning.account_goal_target_text(
                    db, user_id=uid, account_id=account_id)
            expected = feedback_learning.strategy_package_fingerprint(
                target_text=target,
                objective=body.objective,
                experiment_hypothesis=body.experiment_hypothesis,
                reference_time=cutoff,
                **inputs)
            if body.fingerprint.strip() != expected:
                state = {
                    'confirmed': False,
                    'code': 'strategy_fingerprint_mismatch',
                    'message': feedback_learning.STRATEGY_CONFIRMATION_ERRORS[
                        'strategy_fingerprint_mismatch'],
                    'confirmation': None}
            else:
                snapshot = feedback_learning.get_active_policy_snapshot(
                    db, user_id=uid, account_id=account_id)
                snapshot_id = body.policy_snapshot_id
                if snapshot_id is None and snapshot is not None:
                    snapshot_id = snapshot['id']
                if snapshot_id is None:
                    state = {
                        'confirmed': False,
                        'code': 'strategy_confirmation_unavailable',
                        'message': feedback_learning.STRATEGY_CONFIRMATION_ERRORS[
                            'strategy_confirmation_unavailable'],
                        'confirmation': None}
                else:
                    state = feedback_learning.strategy_confirmation_state(
                        db, user_id=uid, account_id=account_id,
                        fingerprint=expected,
                        policy_snapshot_id=snapshot_id,
                        draft_session_id=body.draft_session_id)
        except ValueError as error:
            raise HTTPException(422, _case_retrieval_error_detail(error)) from None
        except Exception:
            raise HTTPException(500, "策略确认校验失败，请稍后重试") from None
    confirmation = state.get('confirmation')
    return {
        'confirmed': bool(state.get('confirmed')),
        'code': state.get('code'),
        'message': state.get('message'),
        'confirmation': (_strategy_confirmation_payload(confirmation)
                         if confirmation else None),
        'schema_version': feedback_learning.STRATEGY_CONFIRMATION_SCHEMA_VERSION,
    }


@creator_router.post("/publications")
def create_publication(body: PublicationRequest, uid: int = Depends(current_user)):
    published = utc_time(body.published_at, "发布时间")
    try:
        with get_db_session() as db:
            account = account_owned(db, body.account_id, uid)
            if body.positioning_experiment_id is not None:
                experiment = db.execute(text("""
                    SELECT id FROM creator_experiments
                    WHERE id=:eid AND user_id=:uid AND account_id=:aid
                """), {"eid": body.positioning_experiment_id, "uid": uid, "aid": body.account_id}).first()
                if experiment is None:
                    raise HTTPException(404, "定位实验不存在")
            params = body.model_dump(exclude={"content_features", "content_url"})
            params.update(uid=uid, platform=account["platform"], published_at=published,
                          content_url=str(body.content_url) if body.content_url else None,
                          features=json.dumps(body.content_features, ensure_ascii=False))
            row = db.execute(text("""
                INSERT INTO content_publications(user_id,account_id,platform,platform_content_id,
                    positioning_experiment_id,title,content_url,published_at,objective,content_features,strategy_version)
                VALUES (:uid,:account_id,:platform,:platform_content_id,:positioning_experiment_id,
                    :title,:content_url,:published_at,:objective,CAST(:features AS jsonb),
                    (SELECT strategy_version FROM account_strategies WHERE account_id=:account_id)) RETURNING *
            """), params).mappings().one()
        return {"publication": dict(row)}
    except IntegrityError:
        raise HTTPException(409, "该平台内容 ID 已登记")


@creator_router.post("/publications/{publication_id}/positioning-experiment")
def link_positioning_experiment(publication_id: int, body: PositioningExperimentLinkRequest,
                                uid: int = Depends(current_user)):
    with get_db_session() as db:
        publication = publication_owned(db, publication_id, uid)
        experiment = db.execute(text("""
            SELECT id FROM creator_experiments
            WHERE id=:eid AND user_id=:uid AND account_id=:aid
        """), {"eid": body.experiment_id, "uid": uid, "aid": publication["account_id"]}).first()
        if experiment is None:
            raise HTTPException(404, "定位实验不存在")
        if publication["positioning_experiment_id"] is not None:
            if int(publication["positioning_experiment_id"]) == body.experiment_id:
                return {"publication": publication}
            raise HTTPException(409, "该发布已关联其他定位实验")
        try:
            row = experiments.link_experiment_publication(
                db, experiment_id=body.experiment_id, publication_id=publication_id,
                user_id=uid, account_id=publication["account_id"])
        except experiments.ExperimentLinkError:
            current = publication_owned(db, publication_id, uid)
            if current["positioning_experiment_id"] == body.experiment_id:
                row = current
            else:
                raise HTTPException(409, "该发布已关联其他定位实验") from None
    return {"publication": row}


def _publication_source_row(db, *, publication_id: int, user_id: int, decision_at=None):
    cutoff = decision_at or datetime.now(timezone.utc)
    return db.execute(text("""
        SELECT s.*
        FROM creator_publication_sources s
        WHERE s.publication_id=:pid AND s.user_id=:uid AND s.recorded_at <= :cutoff
          AND NOT EXISTS (
              SELECT 1 FROM creator_publication_sources newer
              WHERE newer.supersedes_id=s.id AND newer.recorded_at <= :cutoff
          )
        ORDER BY s.recorded_at DESC, s.id DESC LIMIT 1
    """), {"pid": publication_id, "uid": user_id, "cutoff": cutoff}).mappings().first()


def _validate_publication_source(db, *, publication: dict, user_id: int,
                                 draft_version_id: Optional[int], image_session_id: Optional[int]):
    version = None
    if draft_version_id is not None:
        version = db.execute(text("""
            SELECT v.id, v.session_id, v.source, ds.account_id
            FROM creator_draft_versions v
            JOIN creator_draft_sessions ds ON ds.id=v.session_id AND ds.user_id=v.user_id
            WHERE v.id=:vid AND v.user_id=:uid
        """), {"vid": draft_version_id, "uid": user_id}).mappings().first()
        if version is None or version['source'] != 'user' or version['account_id'] != publication['account_id']:
            raise HTTPException(404, '文案版本不存在')
    if image_session_id is not None:
        image = db.execute(text("""
            SELECT s.id, s.draft_version_id, v.session_id, ds.account_id
            FROM creator_image_sessions s
            JOIN creator_draft_versions v ON v.id=s.draft_version_id AND v.user_id=s.user_id
            JOIN creator_draft_sessions ds ON ds.id=v.session_id AND ds.user_id=v.user_id
            WHERE s.id=:sid AND s.user_id=:uid
        """), {"sid": image_session_id, "uid": user_id}).mappings().first()
        if image is None or image['account_id'] != publication['account_id']:
            raise HTTPException(404, '图片会话不存在')
        if image['draft_version_id'] and draft_version_id is not None and image['draft_version_id'] != draft_version_id:
            raise HTTPException(422, '图片会话与文案版本不匹配')
        if version is None:
            version = image
    return version


@creator_router.get("/publications/{publication_id}/source")
def get_publication_source(publication_id: int, decision_at: Optional[datetime] = None,
                          uid: int = Depends(current_user)):
    with get_db_session() as db:
        publication_owned(db, publication_id, uid)
        row = _publication_source_row(db, publication_id=publication_id, user_id=uid,
                                      decision_at=utc_time(decision_at, '决策时间') if decision_at else None)
    return {"source": dict(row) if row else None}


@creator_router.put("/publications/{publication_id}/source")
def link_publication_source(publication_id: int, body: PublicationSourceRequest,
                            uid: int = Depends(current_user)):
    if body.draft_version_id is None and body.image_session_id is None:
        raise HTTPException(422, '至少提供文案版本或图片会话')
    with get_db_session() as db:
        publication = publication_owned(db, publication_id, uid)
        version = _validate_publication_source(
            db, publication=publication, user_id=uid,
            draft_version_id=body.draft_version_id, image_session_id=body.image_session_id)
        draft_session_id = version['session_id'] if version else None
        current = _publication_source_row(db, publication_id=publication_id, user_id=uid)
        requested = {
            'draft_version_id': body.draft_version_id,
            'image_session_id': body.image_session_id,
        }
        if current:
            same = all(current[key] == value for key, value in requested.items())
            if same:
                return {"source": dict(current)}
            if body.supersedes_id != current['id'] or not body.correction_reason:
                raise HTTPException(409, '该发布已有来源，不能静默覆盖')
        elif body.supersedes_id is not None:
            raise HTTPException(409, '待更正的发布来源不存在')
        row = db.execute(text("""
            INSERT INTO creator_publication_sources(
                publication_id, user_id, account_id, draft_session_id, draft_version_id,
                image_session_id, supersedes_id, correction_reason)
            VALUES (:pid,:uid,:aid,:dsid,:vid,:sid,:supersedes,:reason)
            RETURNING *
        """), {
            'pid': publication_id, 'uid': uid, 'aid': publication['account_id'],
            'dsid': draft_session_id, 'vid': body.draft_version_id,
            'sid': body.image_session_id, 'supersedes': body.supersedes_id,
            'reason': body.correction_reason,
        }).mappings().one()
    return {"source": dict(row)}


@creator_router.get("/publications/{publication_id}/feedback-observations")
def list_feedback_observations(publication_id: int, as_of: Optional[datetime] = None,
                               uid: int = Depends(current_user)):
    with get_db_session() as db:
        publication_owned(db, publication_id, uid)
        cutoff = utc_time(as_of, '回放时间') if as_of else datetime.now(timezone.utc)
        rows = db.execute(text("""
            SELECT occurred_at, recorded_at, window_hours, maturity_status, metrics,
                   source, source_record_hash, revision_of_id, revision_reason, id
            FROM creator_feedback_observations
            WHERE user_id=:uid AND publication_id=:pid AND recorded_at <= :cutoff
              AND occurred_at <= :cutoff
            UNION ALL
            SELECT e.event_time AS occurred_at, e.created_at AS recorded_at, NULL::INTEGER AS window_hours,
                   'final'::VARCHAR AS maturity_status,
                   jsonb_build_object('event_type',e.event_type,'amount',e.amount,'attribution_method',e.attribution_method) AS metrics,
                   'business_event'::VARCHAR AS source, e.event_key::VARCHAR AS source_record_hash,
                   NULL::BIGINT AS revision_of_id, NULL::TEXT AS revision_reason, e.id
            FROM business_events e
            WHERE e.user_id=:uid AND e.publication_id=:pid AND e.created_at <= :cutoff
            ORDER BY occurred_at, recorded_at, id
        """), {'uid': uid, 'pid': publication_id, 'cutoff': cutoff}).mappings().all()
    return {'observations': [dict(row) for row in rows]}


@creator_router.get("/publications/{publication_id}/feedback-scores")
def list_feedback_scores(publication_id: int, metric_name: Optional[str] = None,
                         scoring_version: Optional[str] = None,
                         uid: int = Depends(current_user)):
    with get_db_session() as db:
        publication_owned(db, publication_id, uid)
        clauses = ["user_id=:uid", "publication_id=:pid"]
        params = {'uid': uid, 'pid': publication_id}
        if metric_name is not None:
            clauses.append("metric_name=:metric_name")
            params['metric_name'] = metric_name
        if scoring_version is not None:
            clauses.append("scoring_version=:scoring_version")
            params['scoring_version'] = scoring_version
        rows = db.execute(text(f"""
            SELECT * FROM creator_content_scores
            WHERE {' AND '.join(clauses)}
            ORDER BY metric_name, window_hours, calculated_at DESC, id DESC
        """), params).mappings().all()
    return {'scores': [dict(row) for row in rows]}


# 只返回可审计的评分字段；归属用户与账号留在数据库里，不出现在响应里。
SCORE_RESPONSE_FIELDS = ('metric_name', 'window_hours', 'raw_value', 'denominator',
                          'normalized_score', 'baseline_value', 'percentile', 'confidence',
                          'freshness_weight', 'maturity_status', 'comparison_cohort',
                          'scoring_version', 'calculated_at')
SCORE_NUMBER_FIELDS = ('raw_value', 'denominator', 'normalized_score', 'baseline_value',
                        'percentile', 'confidence', 'freshness_weight')


def _score_response_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """Turn one score row into the public fields only."""
    response = {field: row.get(field) for field in SCORE_RESPONSE_FIELDS}
    for field in SCORE_NUMBER_FIELDS:
        value = response[field]
        response[field] = None if value is None else float(value)
    return response


def _resolve_score_window(db, *, publication, requested_window, calculated_at):
    """Choose the observation window the scores are computed from.

    The service scores one observation window at a time: the standard windows
    1/24/72/168 hours and the non-standard bucket (``window_hours IS NULL``).
    A requested standard window that holds no observation falls back to the
    freshest observation that is not older than the requested horizon, so a
    publication with real observations always produces score rows. The score
    row keeps the window of the observation it was computed from, so it never
    claims a window it has no observation for.
    """
    rows = db.execute(text("""
        SELECT window_hours, MAX(occurred_at) AS occurred_at
        FROM creator_feedback_observations
        WHERE user_id=:uid AND account_id=:aid AND publication_id=:pid
          AND source='metric_snapshot' AND occurred_at <= :calculated
        GROUP BY window_hours
    """), {'uid': publication['user_id'], 'aid': publication['account_id'],
           'pid': publication['id'], 'calculated': calculated_at}).mappings().all()
    if requested_window is None:
        return None
    observed = {row['window_hours']: row['occurred_at'] for row in rows}
    if requested_window in observed:
        return requested_window
    published_at = publication['published_at']
    if published_at is not None and published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=timezone.utc)
    ages = {}
    for window, occurred_at in observed.items():
        if occurred_at is None or published_at is None:
            continue
        ages[window] = (occurred_at - published_at).total_seconds() / 3600
    eligible = [window for window, age in ages.items() if age <= requested_window]
    if not eligible:
        return requested_window
    return max(eligible, key=lambda window: ages[window])


@creator_router.post("/publications/{publication_id}/feedback-scores")
def create_feedback_scores(publication_id: int, body: FeedbackScoreRequest,
                            uid: int = Depends(current_user)):
    """Materialise the deterministic scores of one publication.

    The scoring itself stays in the service layer: the route only validates the
    request, checks that the publication belongs to the caller and picks the
    observation window the scores are computed from. Recomputing the same
    window and scoring version replaces the same rows, so a repeated request
    stays idempotent.
    """
    calculated_at = (utc_time(body.calculated_at, '评分时间')
                     if body.calculated_at else datetime.now(timezone.utc))
    with get_db_session() as db:
        publication = publication_owned(db, publication_id, uid, body.account_id)
        window = _resolve_score_window(db, publication=publication,
                                       requested_window=body.window_hours,
                                       calculated_at=calculated_at)
        try:
            rows = feedback_learning.calculate_publication_scores(
                db, publication=publication, window_hours=window,
                scoring_version=body.scoring_version, calculated_at=calculated_at)
        except ValueError:
            raise HTTPException(422, '评分参数与发布记录不匹配')
        except SQLAlchemyError:
            raise HTTPException(500, '评分落库失败，请稍后重试')
    return {'scores': [_score_response_row(row) for row in rows]}


@creator_router.post("/publications/{publication_id}/feedback-observations")
def create_feedback_observation(publication_id: int, body: FeedbackObservationRequest,
                                uid: int = Depends(current_user)):
    occurred = utc_time(body.occurred_at, '观察时间')
    with get_db_session() as db:
        publication = publication_owned(db, publication_id, uid)
        if occurred < publication['published_at'].astimezone(timezone.utc):
            raise HTTPException(422, '观察时间不能早于发布时间')
        if body.revision_of_id is not None:
            prior = db.execute(text("""
                SELECT id, publication_id, user_id FROM creator_feedback_observations
                WHERE id=:oid AND publication_id=:pid AND user_id=:uid
            """), {'oid': body.revision_of_id, 'pid': publication_id, 'uid': uid}).mappings().first()
            if prior is None:
                raise HTTPException(404, '待修订的反馈观察不存在')
            if not body.revision_reason:
                raise HTTPException(422, '反馈修订必须说明原因')
        existing = db.execute(text("""
            SELECT * FROM creator_feedback_observations
            WHERE user_id=:uid AND publication_id=:pid AND source=:source
              AND source_record_hash=:hash
        """), {'uid': uid, 'pid': publication_id, 'source': body.source,
               'hash': body.source_record_hash}).mappings().first()
        if existing:
            if dict(existing)['metrics'] != body.metrics or existing['occurred_at'] != occurred:
                raise HTTPException(409, '相同反馈来源版本不能改写')
            return {'observation': dict(existing)}
        row = db.execute(text("""
            INSERT INTO creator_feedback_observations(
                publication_id, user_id, account_id, occurred_at, window_hours,
                maturity_status, metrics, source, source_record_hash, revision_of_id, revision_reason)
            VALUES (:pid,:uid,:aid,:occurred,:window,:maturity,CAST(:metrics AS jsonb),:source,:hash,:revision,:reason)
            RETURNING *
        """), {'pid': publication_id, 'uid': uid, 'aid': publication['account_id'],
               'occurred': occurred, 'window': body.window_hours,
               'maturity': body.maturity_status, 'metrics': json.dumps(body.metrics, ensure_ascii=False),
               'source': body.source, 'hash': body.source_record_hash,
               'revision': body.revision_of_id, 'reason': body.revision_reason}).mappings().one()
    return {'observation': dict(row)}


@creator_router.post("/publications/{publication_id}/image-links")
def link_publication_images(publication_id: int, body: dict, uid: int = Depends(current_user)):
    image_session_id = body.get("image_session_id")
    if not isinstance(image_session_id, int) or image_session_id <= 0:
        raise HTTPException(422, "图片会话无效")
    with get_db_session() as db:
        publication = publication_owned(db, publication_id, uid)
        session = db.execute(text("""
            SELECT s.id, s.aspect_ratio, s.image_count
            FROM creator_image_sessions s
            JOIN creator_draft_versions v ON v.id=s.draft_version_id AND v.user_id=s.user_id
            JOIN creator_draft_sessions ds ON ds.id=v.session_id AND ds.account_id=:aid
            WHERE s.id=:sid AND s.user_id=:uid
        """), {"sid": image_session_id, "uid": uid, "aid": publication["account_id"]}).mappings().first()
        if session is None:
            raise HTTPException(404, "图片会话不存在")
        existing = db.execute(text("""
            SELECT id FROM publication_image_links
            WHERE publication_id=:pid AND image_session_id=:sid
        """), {"pid": publication_id, "sid": image_session_id}).scalar_one_or_none()
        if existing is None:
            db.execute(text("""
                INSERT INTO publication_image_links(publication_id, image_session_id)
                VALUES (:pid, :sid)
            """), {"pid": publication_id, "sid": image_session_id})
    return {"image_session": {"image_session_id": image_session_id,
                               "aspect_ratio": session["aspect_ratio"],
                               "image_count": session["image_count"]}}


@creator_router.get("/publications")
def list_publications(account_id: int, limit: int = Query(100, ge=1, le=100), uid: int = Depends(current_user)):
    with get_db_session() as db:
        account_owned(db, account_id, uid)
        rows = db.execute(text("""
            WITH recent AS (
                SELECT * FROM content_publications WHERE account_id=:aid AND user_id=:uid
                ORDER BY published_at DESC,id DESC LIMIT :lim
            ), events AS (
                SELECT publication_id,
                    COUNT(*) FILTER (WHERE event_type='consultation') AS consultations,
                    COUNT(*) FILTER (WHERE event_type='valid_lead') AS leads,
                    COUNT(*) FILTER (WHERE event_type='order') AS orders,
                    SUM(CASE WHEN event_type='refund' THEN -amount ELSE amount END) AS revenue
                FROM business_events WHERE account_id=:aid AND user_id=:uid
                    AND publication_id IN (SELECT id FROM recent) GROUP BY publication_id
            )
            SELECT p.*,m.snapshot_time,m.views,m.likes,m.favorites,m.comments,m.shares,m.followers_gained,
                m.impressions,m.profile_visits, COALESCE(e.consultations,0) AS consultations,
                CASE WHEN m.snapshot_time IS NULL THEN NULL ELSE COALESCE(e.leads,0) END AS leads,
                COALESCE(e.orders,0) AS orders,
                CASE WHEN m.snapshot_time IS NULL THEN NULL ELSE COALESCE(e.revenue,0) END AS revenue
            FROM recent p LEFT JOIN events e ON e.publication_id=p.id LEFT JOIN LATERAL (
                SELECT * FROM metric_snapshots WHERE publication_id=p.id ORDER BY snapshot_time DESC,id DESC LIMIT 1
            ) m ON TRUE ORDER BY p.published_at DESC,p.id DESC
        """), {"aid": account_id, "uid": uid, "lim": limit}).mappings().all()
    publications = [dict(r) for r in rows]
    if publications:
        with get_db_session() as db:
            links = db.execute(text("""
                SELECT l.publication_id, l.image_session_id, s.aspect_ratio, s.image_count
                FROM publication_image_links l
                JOIN creator_image_sessions s ON s.id=l.image_session_id
                WHERE l.publication_id = ANY(:ids)
                ORDER BY l.publication_id, l.link_order, l.id
            """), {"ids": [p["id"] for p in publications]}).mappings().all()
        by_publication = {}
        for link in links:
            by_publication.setdefault(link["publication_id"], []).append({
                "image_session_id": link["image_session_id"],
                "aspect_ratio": link["aspect_ratio"],
                "image_count": link["image_count"],
            })
        for publication in publications:
            publication["image_sessions"] = by_publication.get(publication["id"], [])
    return {"publications": publications}


@creator_router.post("/metrics")
def save_metrics(body: MetricsRequest, uid: int = Depends(current_user)):
    observed = utc_time(body.snapshot_time, "快照时间")
    if all(getattr(body, key) is None for key in METRICS):
        raise HTTPException(422, "至少填写一项已知指标")
    with get_db_session() as db:
        pub = publication_owned(db, body.publication_id, uid)
        if observed < pub["published_at"].astimezone(timezone.utc):
            raise HTTPException(422, "快照时间不能早于发布")
        params = body.model_dump()
        params["snapshot_time"] = observed
        row = db.execute(text("""
            INSERT INTO metric_snapshots(publication_id,snapshot_time,impressions,views,likes,favorites,
                comments,shares,followers_gained,profile_visits)
            VALUES (:publication_id,:snapshot_time,:impressions,:views,:likes,:favorites,:comments,:shares,
                :followers_gained,:profile_visits)
            ON CONFLICT(publication_id,snapshot_time) DO UPDATE SET
                impressions=EXCLUDED.impressions,views=EXCLUDED.views,likes=EXCLUDED.likes,
                favorites=EXCLUDED.favorites,comments=EXCLUDED.comments,shares=EXCLUDED.shares,
                followers_gained=EXCLUDED.followers_gained,profile_visits=EXCLUDED.profile_visits RETURNING *
        """), params).mappings().one()
        feedback_learning.append_metric_observation(db, publication=pub, snapshot=dict(row))
    return {"snapshot": dict(row)}


@creator_router.get("/publications/{publication_id}/metrics")
def metric_history(publication_id: int, uid: int = Depends(current_user)):
    with get_db_session() as db:
        publication_owned(db, publication_id, uid)
        rows = db.execute(text("SELECT * FROM metric_snapshots WHERE publication_id=:id "
                               "ORDER BY snapshot_time DESC,id DESC LIMIT 100"),
                          {"id": publication_id}).mappings().all()
    return {"snapshots": [dict(r) for r in rows]}


@creator_router.post("/business-events")
def save_business_event(body: BusinessEventRequest, uid: int = Depends(current_user)):
    when = utc_time(body.event_time, "经营事件时间")
    if body.event_type in ("consultation", "valid_lead") and body.amount != 0:
        raise HTTPException(422, "咨询和线索金额应为零")
    with get_db_session() as db:
        account_owned(db, body.account_id, uid)
        if body.publication_id is not None:
            pub = publication_owned(db, body.publication_id, uid, body.account_id)
            if when < pub["published_at"].astimezone(timezone.utc):
                raise HTTPException(422, "经营事件不能早于关联笔记发布")
        params = body.model_dump()
        params.update(uid=uid, event_key=str(body.event_key), event_time=when,
                      attribution="user_confirmed" if body.publication_id else "unknown")
        # 重试同一个 event_key 返回原事件，不额外增加次数或金额。
        row = db.execute(text("""
            INSERT INTO business_events(user_id,account_id,publication_id,event_key,event_type,event_time,amount,attribution_method)
            VALUES (:uid,:account_id,:publication_id,CAST(:event_key AS uuid),:event_type,:event_time,:amount,:attribution)
            ON CONFLICT(user_id,event_key) DO NOTHING RETURNING *
        """), params).mappings().first()
        if row is None:
            row = db.execute(text("SELECT * FROM business_events WHERE user_id=:uid AND event_key=CAST(:event_key AS uuid)"),
                             params).mappings().one()
            if row["account_id"] != body.account_id or row["event_type"] != body.event_type or row["amount"] != body.amount or row["publication_id"] != body.publication_id:
                raise HTTPException(409, "此事件标识已用于其他经营记录")
    return {"event": dict(row)}


@creator_router.get('/accounts/{account_id}/baseline')
def get_account_baseline(account_id: int, hours: int = 24, publication_id: Optional[int] = None,
                         uid: int = Depends(current_user)):
    if hours not in (24, 72, 168):
        raise HTTPException(422, '请选择发布后 24 小时、72 小时或 7 天')
    with get_db_session() as db:
        account_owned(db, account_id, uid)
        target = publication_owned(db, publication_id, uid, account_id) if publication_id is not None else None
        return account_baseline(db, account_id, uid, hours, target)


@creator_router.get("/references")
def list_references(account_id: int, limit: int = Query(100, ge=1, le=100), uid: int = Depends(current_user)):
    with get_db_session() as db:
        account = account_owned(db, account_id, uid)
        if account["platform"] != "bilibili":
            raise HTTPException(422, "B站参考内容需要关联 B 站账号")
        rows = db.execute(text("""
            SELECT id,platform,source_id,card,preferences,created_at,updated_at
            FROM creator_references WHERE account_id=:aid
            ORDER BY updated_at DESC,id DESC LIMIT :lim
        """), {"aid": account_id, "lim": limit}).mappings().all()
    return {"references": [dict(row) for row in rows]}


@creator_router.get("/references/search")
def search_references(account_id: int, q: str = Query("", max_length=100),
                      intent: Optional[Literal["inspiration", "research", "avoid"]] = None,
                      limit: int = Query(20, ge=1, le=50), uid: int = Depends(current_user)):
    with get_db_session() as db:
        account = account_owned(db, account_id, uid)
        if account["platform"] != "bilibili":
            raise HTTPException(422, "B站参考内容需要关联 B 站账号")
        rows = db.execute(text("""
            SELECT id,platform,source_id,card,preferences,created_at,updated_at
            FROM creator_references
            WHERE account_id=:aid AND (:intent IS NULL OR preferences->>'intent'=:intent)
              AND (:pattern='' OR card->>'title' ILIKE :pattern
                   OR COALESCE(card->>'topic','') ILIKE :pattern
                   OR COALESCE(card->>'insight','') ILIKE :pattern
                   OR preferences->>'note' ILIKE :pattern)
            ORDER BY updated_at DESC,id DESC LIMIT :lim
        """), {"aid": account_id, "intent": intent, "pattern": f"%{q}%" if q else "", "lim": limit}).mappings().all()
    return {"references": [dict(row) for row in rows]}


@creator_router.get("/references/{source_id}")
def get_reference(account_id: int, source_id: str, uid: int = Depends(current_user)): 
    with get_db_session() as db:
        account = account_owned(db, account_id, uid)
        if account["platform"] != "bilibili":
            raise HTTPException(422, "B站参考内容需要关联 B 站账号")
        row = db.execute(text("""
            SELECT id,platform,source_id,card,preferences,created_at,updated_at
            FROM creator_references WHERE account_id=:aid AND platform='bilibili' AND source_id=:sid
        """), {"aid": account_id, "sid": source_id}).mappings().first()
    return {"reference": dict(row) if row else None}


@creator_router.post("/references")
def upsert_reference(body: ReferenceRequest, uid: int = Depends(current_user)):
    with get_db_session() as db:
        account = account_owned(db, body.account_id, uid)
        if account["platform"] != "bilibili":
            raise HTTPException(422, "B站参考内容需要关联 B 站账号")
        row = save_reference(db, body.account_id, body.source_id, body.preferences)
        if row is None:
            raise HTTPException(404, "视频不存在或尚未进入内容池")
    return {"reference": dict(row)}


@creator_router.delete("/references/{reference_id}")
def delete_reference(reference_id: int, uid: int = Depends(current_user)):
    with get_db_session() as db:
        row = db.execute(text("""
            DELETE FROM creator_references r USING creator_accounts a
            WHERE r.id=:rid AND r.account_id=a.id AND a.user_id=:uid RETURNING r.id
        """), {"rid": reference_id, "uid": uid}).first()
    if row is None:
        raise HTTPException(404, "参考内容不存在")
    return {"deleted": reference_id}


@creator_router.get("/feedback-summary")
def feedback_summary(account_id: int, uid: int = Depends(current_user)): 
    with get_db_session() as db:
        account_owned(db, account_id, uid)
        data = dict(db.execute(text("""
            WITH latest AS (
                SELECT p.id,m.* FROM content_publications p LEFT JOIN LATERAL (
                    SELECT ms.views,ms.likes,ms.favorites,ms.comments,ms.shares,ms.followers_gained
                    FROM metric_snapshots ms WHERE ms.publication_id=p.id ORDER BY snapshot_time DESC,id DESC LIMIT 1
                ) m ON TRUE WHERE p.account_id=:aid AND p.user_id=:uid
            ) SELECT COUNT(*) AS publication_count,COUNT(views) AS measured_publications,
                SUM(views) AS views,SUM(likes) AS likes,SUM(favorites) AS favorites,
                SUM(comments) AS comments,SUM(shares) AS shares,SUM(followers_gained) AS followers_gained,
                SUM(views) FILTER(WHERE favorites IS NOT NULL) AS favorite_denominator,
                SUM(favorites) FILTER(WHERE views IS NOT NULL) AS favorite_numerator,
                SUM(views) FILTER(WHERE followers_gained IS NOT NULL) AS follow_denominator,
                SUM(followers_gained) FILTER(WHERE views IS NOT NULL) AS follow_numerator
            FROM latest
        """), {"aid": account_id, "uid": uid}).mappings().one())
        business = dict(db.execute(text("""
            SELECT COUNT(*) FILTER(WHERE event_type='consultation') AS consultations,
                COUNT(*) FILTER(WHERE event_type='valid_lead') AS leads,
                COUNT(*) FILTER(WHERE event_type='order') AS orders,
                COALESCE(SUM(amount) FILTER(WHERE event_type='order'),0) AS gross_revenue,
                COALESCE(SUM(amount) FILTER(WHERE event_type='refund'),0) AS refunds,
                COUNT(*) FILTER(WHERE event_type='valid_lead' AND publication_id IS NULL) AS unattributed_leads,
                COALESCE(SUM(CASE WHEN event_type='refund' THEN -amount ELSE amount END)
                    FILTER(WHERE publication_id IS NULL), 0) AS unattributed_revenue
            FROM business_events WHERE user_id=:uid AND account_id=:aid
        """), {"aid": account_id, "uid": uid}).mappings().one())
        # 只用存在阅读快照且归因明确的笔记计算获客率。
        lead_pair = db.execute(text("""
            SELECT SUM(m.views) AS views,COALESCE(SUM(e.leads),0) AS leads FROM content_publications p
            JOIN LATERAL (SELECT views FROM metric_snapshots WHERE publication_id=p.id
                ORDER BY snapshot_time DESC,id DESC LIMIT 1) m ON m.views IS NOT NULL
            LEFT JOIN LATERAL (SELECT COUNT(*) AS leads FROM business_events WHERE publication_id=p.id
                AND user_id=:uid AND event_type='valid_lead') e ON TRUE
            WHERE p.account_id=:aid AND p.user_id=:uid
        """), {"aid": account_id, "uid": uid}).mappings().one()
    data["favorite_rate"] = rate(data.pop("favorite_numerator"), data.pop("favorite_denominator"))
    data["follow_rate"] = rate(data.pop("follow_numerator"), data.pop("follow_denominator"))
    data.update(business)
    data["revenue"] = business["gross_revenue"] - business["refunds"]
    data["lead_rate"] = rate(lead_pair["leads"], lead_pair["views"])
    return {"summary": data, "notes": [
        "累计指标只取每篇最新快照，空白为未知，未采集的笔记不参与率的计算。",
        "经营数据为人工事件次数，尚未按客户去重，未录入不代表没有发生。",
        "获客率仅包含已归因且有阅读量的笔记，不代表因果关系。",
        "本页为全量累计统计，不是同龄期效果对比，不自动调整账号核心价值。"
    ]}


# ── Task 9B: image credentials, sessions, reference images ──────────────────

class ApiCredentialsRequest(Input):
    provider: str = Field(min_length=1, max_length=64)
    api_key: str = Field(min_length=1, max_length=512)
    model_id: str = Field(min_length=1, max_length=128, alias="model_id")
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True, protected_namespaces=())


@creator_router.get("/settings/api-credentials")
def list_api_credentials(uid: int = Depends(current_user)):
    with get_db_session() as db:
        providers = creds.list_providers(db, user_id=uid)
    return {"credentials": providers}


@creator_router.put("/settings/api-credentials")
def upsert_api_credentials(body: ApiCredentialsRequest, uid: int = Depends(current_user)):
    with get_db_session() as db:
        result = creds.save_credentials(db, user_id=uid, provider=body.provider,
                                        api_key=body.api_key, model_id=body.model_id)
    return {"credential": result}


class ImageSessionCreateRequest(Input):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True, protected_namespaces=())
    draft_version_id: int = Field(gt=0)
    aspect_ratio: Literal["3:4", "1:1"] = "3:4"
    image_count: int = Field(ge=1, le=9)
    provider: Optional[str] = Field(None, max_length=64)
    model_id: Optional[str] = Field(None, max_length=128)


@creator_router.post("/image-sessions")
def create_image_session(body: ImageSessionCreateRequest, uid: int = Depends(current_user)):
    with get_db_session() as db:
        session = images.create_image_session(
            db, user_id=uid, draft_version_id=body.draft_version_id,
            aspect_ratio=body.aspect_ratio, image_count=body.image_count,
            provider=body.provider, model_id=body.model_id,
        )
    return {"session": session}


@creator_router.get("/image-sessions/{session_id}")
def get_image_session(session_id: int, uid: int = Depends(current_user)):
    with get_db_session() as db:
        data = images.get_image_session(db, user_id=uid, session_id=session_id)
    return data


@creator_router.get("/image-sessions/{session_id}/tasks/active")
def get_active_image_task(session_id: int, uid: int = Depends(current_user)):
    with get_db_session() as db:
        task = db.execute(text("""
            SELECT t.id, t.client_task_id, t.status, t.prompt_set, t.created_at
            FROM creator_image_tasks t
            JOIN creator_image_sessions s ON s.id=t.image_session_id AND s.user_id=t.user_id
            WHERE t.user_id=:uid AND t.image_session_id=:sid AND t.status='running'
            ORDER BY t.id DESC LIMIT 1
        """), {"uid": uid, "sid": session_id}).mappings().first()
    return {"task": dict(task) if task else None}


@creator_router.get("/image-sessions/{session_id}/tasks/{task_id}")
def get_image_task(session_id: int, task_id: UUID, uid: int = Depends(current_user)):
    with get_db_session() as db:
        task = db.execute(text("""
            SELECT t.id, t.status, t.prompt_set, t.generated_asset_ids, t.error_message, t.created_at
            FROM creator_image_tasks t
            WHERE t.user_id=:uid AND t.image_session_id=:sid AND t.client_task_id=:ctid
        """), {"uid": uid, "sid": session_id, "ctid": str(task_id)}).mappings().first()
    if task is None:
        raise HTTPException(404, "生成任务不存在")
    return dict(task)


class ImageGenerateRequest(Input):
    client_task_id: UUID
    prompts: List[str] = Field(min_length=1, max_length=9)


@creator_router.post("/image-sessions/{session_id}/generate")
async def generate_images(session_id: int, body: ImageGenerateRequest, uid: int = Depends(current_user), authorization: Optional[str] = Header(None)):
    import asyncio as _asyncio
    with get_db_session() as db:
        session = db.execute(text("""
            SELECT id, user_id, draft_version_id, provider, model_id, aspect_ratio, image_count
            FROM creator_image_sessions WHERE user_id=:uid AND id=:sid FOR UPDATE
        """), {"uid": uid, "sid": session_id}).mappings().first()
        if session is None:
            raise HTTPException(404, "图片会话不存在")
        # Verify prompt count matches reference image count
        ref_count = db.execute(text("""
            SELECT COUNT(*) FROM creator_image_assets
            WHERE user_id=:uid AND image_session_id=:sid AND asset_type='reference'
        """), {"uid": uid, "sid": session_id}).scalar_one()
        if len(body.prompts) != ref_count:
            raise HTTPException(422, f"prompt 数量（{len(body.prompts)}）必须等于参考图数量（{ref_count}）")
        task, just_created = images.create_image_task(
            db, user_id=uid, image_session_id=session_id,
            client_task_id=body.client_task_id,
            prompt_set=[{"prompt": p, "ref_index": i + 1} for i, p in enumerate(body.prompts)],
        )
        task_db_id = task["id"]

    if just_created:
        async def _run_generation():
            from src.utils.database import get_db_session as _get_db
            node_url = os.getenv("CREATOR_AGENT_URL", "http://127.0.0.1:8765/internal/generate-images")
            secret = os.getenv("CREATOR_SERVICE_SECRET")
            parsed = httpx.URL(node_url).copy_with(path="/internal/generate-images", query=None, fragment=None)
            if parsed.scheme not in ("http", "https") or parsed.host not in ("127.0.0.1", "::1", "localhost", "creator-agent") or not secret:
                with _get_db() as db:
                    images.fail_image_task(db, task_id=task_db_id, user_id=uid,
                                           error_message="图片生成服务未配置")
                return
            # Build pre-signed reference image URLs
            with _get_db() as db:
                refs = db.execute(text("""
                    SELECT storage_key, ref_index FROM creator_image_assets
                    WHERE user_id=:uid AND image_session_id=:sid AND asset_type='reference'
                    ORDER BY ref_index
                """), {"uid": uid, "sid": session_id}).mappings().all()
                # Get user's API key
                provider = session.get("provider") or "openai"
                try:
                    key_info = creds.get_credentials(db, user_id=uid, provider=provider)
                except HTTPException:
                    images.fail_image_task(db, task_id=task_db_id, user_id=uid,
                                           error_message="API key 未配置，请先在设置中配置供应商")
                    return
                request_body = {
                    "referenceImageUrls": [image_store().presigned_get_url(r["storage_key"], 300) for r in refs],
                    "prompts": body.prompts,
                    "aspectRatio": session["aspect_ratio"],
                    "provider": provider,
                    "modelId": key_info["model_id"],
                    "apiKey": key_info["api_key"],
                }
            try:
                async with httpx.AsyncClient(timeout=120, follow_redirects=False, trust_env=False) as client:
                    resp = await client.post(parsed, json=request_body,
                                              headers={"x-bombo-service-key": secret,
                                                       "Authorization": authorization or ""})
                if resp.status_code != 200:
                    with _get_db() as db:
                        images.fail_image_task(db, task_id=task_db_id, user_id=uid,
                                               error_message="图片生成失败，请稍后重试")
                    return
                data = resp.json()
                import base64
                generated_ids = []
                generated_keys = []
                store = image_store()
                image_values = data.get("images", [])
                if len(image_values) != len(refs):
                    raise ValueError("provider returned an unexpected image count")
                old_keys = []
                try:
                    with _get_db() as db:
                        old_keys = [row["storage_key"] for row in db.execute(text("""
                            SELECT storage_key FROM creator_image_assets
                            WHERE user_id=:uid AND image_session_id=:sid AND asset_type='generated'
                        """), {"uid": uid, "sid": session_id}).mappings().all()]
                        db.execute(text("""
                            DELETE FROM creator_image_assets
                            WHERE user_id=:uid AND image_session_id=:sid AND asset_type='generated'
                        """), {"uid": uid, "sid": session_id})
                        for i, img_b64 in enumerate(image_values):
                            img_bytes = base64.b64decode(img_b64, validate=True)
                            storage_key = f"{uid}/{session_id}/generated/{uuid4()}.jpg"
                            store.put(storage_key, img_bytes, "image/jpeg")
                            generated_keys.append(storage_key)
                            row = db.execute(text("""
                                INSERT INTO creator_image_assets(user_id, image_session_id, asset_type,
                                                                storage_key, mime_type, byte_size, ref_index, provider, model_id)
                                VALUES (:uid, :sid, 'generated', :key, 'image/jpeg', :size, :idx, :provider, :model)
                                RETURNING id
                            """), {"uid": uid, "sid": session_id, "key": storage_key,
                                   "size": len(img_bytes), "idx": i + 1,
                                   "provider": provider, "model": key_info.get("model_id", "")}).mappings().one()
                            generated_ids.append(row["id"])
                        images.complete_image_task(db, task_id=task_db_id, user_id=uid, asset_ids=generated_ids)
                    for key in old_keys:
                        try:
                            store.delete(key)
                        except Exception:
                            pass
                except Exception:
                    for key in generated_keys:
                        try: store.delete(key)
                        except Exception: pass
                    raise
            except Exception:
                with _get_db() as db:
                    images.fail_image_task(db, task_id=task_db_id, user_id=uid,
                                           error_message="图片生成失败，请稍后重试")
        _task = _asyncio.create_task(_run_generation())
        _running_image_tasks.add(_task)
        _task.add_done_callback(_running_image_tasks.discard)

    return {"task_id": task["client_task_id"], "status": task["status"]}


# MIME signature prefixes for image types (JPG/PNG/WebP only)
_MIME_SIGNATURES = [
    (b'\xff\xd8\xff', 'image/jpeg'),
    (b'\x89PNG', 'image/png'),
    (b'RIFF', 'image/webp'),  # RIFF....WEBP
]


def _detect_image_mime(data: bytes) -> Optional[str]:
    """Return MIME type if data matches a known image signature, else None."""
    for prefix, mime in _MIME_SIGNATURES:
        if data[:len(prefix)] == prefix:
            # WebP needs second check: bytes 8-12 == b'WEBP'
            if mime == 'image/webp' and data[8:12] != b'WEBP':
                continue
            return mime
    return None


@creator_router.post("/image-sessions/{session_id}/reference-images")
async def upload_reference_images(
    session_id: int,
    files: List[UploadFile] = File(...),
    uid: int = Depends(current_user),
):
    MAX_SIZE = 10 * 1024 * 1024  # 10 MB per file
    MAX_FILES = 9
    MAX_TOTAL = 100 * 1024 * 1024  # 100 MB total per request
    if len(files) > MAX_FILES:
        raise HTTPException(422, f"一次最多上传 {MAX_FILES} 张参考图")
    # Read all files to check total size, then rewind
    file_datas = []
    for f in files:
        data = await f.read(MAX_SIZE + 1)
        if len(data) > MAX_SIZE:
            raise HTTPException(422, '单张图片不能超过 10 MB')
        file_datas.append(data)
    total_size = sum(len(d) for d in file_datas)
    if total_size > MAX_TOTAL:
        raise HTTPException(422, f"本次上传总大小超过 100 MB（{total_size // 1024 // 1024} MB）")
    # Use file_datas for the rest of the upload loop
    with get_db_session() as db:
        session = db.execute(text("""
            SELECT id, user_id, status, image_count, provider FROM creator_image_sessions
            WHERE user_id=:uid AND id=:sid FOR UPDATE
        """), {"uid": uid, "sid": session_id}).mappings().first()
        if session is None:
            raise HTTPException(404, "图片会话不存在")
        if session["status"] != "active":
            raise HTTPException(409, "图片会话已归档，不可再上传参考图")

        # Count existing reference images and enforce session total ≤ 9
        existing_refs = db.execute(text("""
            SELECT ref_index FROM creator_image_assets
            WHERE user_id=:uid AND image_session_id=:sid AND asset_type='reference'
        """), {"uid": uid, "sid": session_id}).mappings().all()
        total = len(existing_refs)
        limit = min(session['image_count'], {'openai': 4, 'stability': 3}.get(session['provider'], 9))
        if total + len(files) > limit:
            raise HTTPException(422, f'本组最多上传 {limit} 张参考图')
        available = iter(sorted(set(range(1, limit + 1)) - {r['ref_index'] for r in existing_refs}))

        created_assets = []
        uploaded_keys = []
        store = image_store()
        try:
            for file, data in zip(files, file_datas):
                if len(data) > MAX_SIZE:
                    raise HTTPException(422, "单张图片不能超过 10 MB")
                mime = _detect_image_mime(data)
                if mime is None:
                    raise HTTPException(422, "只支持 JPG、PNG、WebP 格式图片")
                extension = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}[mime]
                next_index = next(available)
                storage_key = f"{uid}/{session_id}/reference/{uuid4()}.{extension}"
                store.put(storage_key, data, mime)
                uploaded_keys.append(storage_key)
                asset = images.add_reference_image(
                    db, user_id=uid, image_session_id=session_id,
                    storage_key=storage_key, mime_type=mime,
                    byte_size=len(data), ref_index=next_index,
                )
                asset.pop('storage_key', None)
                created_assets.append(asset)
        except HTTPException:
            for key in uploaded_keys:
                try: store.delete(key)
                except Exception: pass
            raise
        except Exception as exc:
            for key in uploaded_keys:
                try: store.delete(key)
                except Exception: pass
            db.rollback()
            raise HTTPException(503, "图片存储暂不可用，请稍后重试") from exc

    return {"assets": created_assets}


@creator_router.get("/image-assets/{asset_id}/content")
def get_image_asset_content(asset_id: int, uid: int = Depends(current_user)):
    with get_db_session() as db:
        asset = db.execute(text("""
            SELECT storage_key, mime_type FROM creator_image_assets
            WHERE user_id=:uid AND id=:aid
        """), {"uid": uid, "aid": asset_id}).mappings().first()
    if asset is None:
        raise HTTPException(404, "图片资产不存在")
    try:
        data = image_store().get(asset["storage_key"])
    except Exception as exc:
        raise HTTPException(503, "图片暂不可用") from exc
    return Response(content=data, media_type=asset["mime_type"], headers={"Cache-Control": "private, no-store"})


@creator_router.post("/image-sessions/{session_id}/upload-final")
async def upload_final_images(
    session_id: int,
    files: List[UploadFile] = File(...),
    uid: int = Depends(current_user),
):
    if len(files) > 9:
        raise HTTPException(422, "一次最多上传 9 张成品图")
    with get_db_session() as db:
        session = db.execute(text("""
            SELECT id, image_count, status FROM creator_image_sessions
            WHERE user_id=:uid AND id=:sid
        """), {"uid": uid, "sid": session_id}).mappings().first()
        if session is None:
            raise HTTPException(404, "图片会话不存在")
        if session["status"] != "active":
            raise HTTPException(409, "图片会话已归档，不可上传成品图")
        generated = db.execute(text("""
            SELECT ref_index FROM creator_image_assets
            WHERE user_id=:uid AND image_session_id=:sid AND asset_type='generated'
            ORDER BY ref_index
        """), {"uid": uid, "sid": session_id}).scalars().all()
        if not generated or len(files) > len(generated):
            raise HTTPException(422, "请先生成对应数量的底图")
        existing = db.execute(text("""
            SELECT ref_index FROM creator_image_assets
            WHERE user_id=:uid AND image_session_id=:sid AND asset_type='final'
        """), {"uid": uid, "sid": session_id}).scalars().all()
        available = iter([idx for idx in generated if idx not in existing])
        store = image_store()
        assets, keys = [], []
        try:
            for file in files:
                data = await file.read(10 * 1024 * 1024 + 1)
                if len(data) > 10 * 1024 * 1024:
                    raise HTTPException(422, "单张图片不能超过 10 MB")
                mime = _detect_image_mime(data)
                if mime is None:
                    raise HTTPException(422, "只支持 JPG、PNG、WebP 格式图片")
                requested_index = None
                if file.filename:
                    import re
                    match = re.search(r"(?:image|page)[-_ ](\d+)", file.filename, re.IGNORECASE)
                    if match:
                        requested_index = int(match.group(1))
                if requested_index is not None:
                    if requested_index not in generated or requested_index in existing:
                        raise HTTPException(409, "该图片序号不可用")
                    ref_index = requested_index
                    existing.append(ref_index)
                else:
                    try:
                        ref_index = next(available)
                    except StopIteration:
                        raise HTTPException(409, "该图片会话的成品图已全部上传")
                extension = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp"}[mime]
                key = f"{uid}/{session_id}/final/{uuid4()}.{extension}"
                store.put(key, data, mime)
                keys.append(key)
                asset = db.execute(text("""
                    INSERT INTO creator_image_assets(user_id, image_session_id, asset_type,
                        storage_key, mime_type, byte_size, ref_index)
                    VALUES (:uid,:sid,'final',:key,:mime,:size,:idx)
                    RETURNING id, asset_type, mime_type, byte_size, ref_index, created_at
                """), {"uid": uid, "sid": session_id, "key": key, "mime": mime,
                       "size": len(data), "idx": ref_index}).mappings().one()
                assets.append(dict(asset))
        except HTTPException:
            for key in keys:
                try: store.delete(key)
                except Exception: pass
            raise
        except Exception as exc:
            for key in keys:
                try: store.delete(key)
                except Exception: pass
            db.rollback()
            raise HTTPException(503, "图片存储暂不可用，请稍后重试") from exc
    return {"assets": assets}


@creator_router.get("/image-sessions/{session_id}/export")
def export_image_session(session_id: int, uid: int = Depends(current_user)):
    import zipfile
    from io import BytesIO
    with get_db_session() as db:
        session = db.execute(text("""
            SELECT id FROM creator_image_sessions WHERE user_id=:uid AND id=:sid
        """), {"uid": uid, "sid": session_id}).first()
        if session is None:
            raise HTTPException(404, "图片会话不存在")
        assets = db.execute(text("""
            SELECT storage_key, mime_type, ref_index FROM creator_image_assets
            WHERE user_id=:uid AND image_session_id=:sid AND asset_type='final'
            ORDER BY ref_index, id
        """), {"uid": uid, "sid": session_id}).mappings().all()
    output = BytesIO()
    try:
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
            for index, asset in enumerate(assets, 1):
                suffix = "png" if asset["mime_type"] == "image/png" else "webp" if asset["mime_type"] == "image/webp" else "jpg"
                archive.writestr(f"image-{index}.{suffix}", image_store().get(asset["storage_key"]))
    except Exception as exc:
        raise HTTPException(503, "图片导出暂不可用，请稍后重试") from exc
    return Response(content=output.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="bombo-images-{session_id}.zip"'})


@creator_router.delete("/image-assets/{asset_id}")
def delete_image_asset(asset_id: int, uid: int = Depends(current_user)):
    with get_db_session() as db:
        asset = db.execute(text("""
            SELECT id, image_session_id, asset_type, storage_key FROM creator_image_assets
            WHERE user_id=:uid AND id=:aid
        """), {"uid": uid, "aid": asset_id}).mappings().first()
        if asset is None:
            raise HTTPException(404, "图片资产不存在")
        if asset["asset_type"] != 'reference':
            raise HTTPException(409, "只能删除参考图，生成图和成品图不可删除")
        session = db.execute(text("""
            SELECT status FROM creator_image_sessions
            WHERE user_id=:uid AND id=:sid
        """), {"uid": uid, "sid": asset["image_session_id"]}).mappings().one()
        if session["status"] != 'active':
            raise HTTPException(409, "图片会话已归档，不可删除参考图")
        try:
            image_store().delete(asset["storage_key"])
        except Exception as exc:
            raise HTTPException(503, "图片存储暂不可用，未删除参考图") from exc
        db.execute(text("""
            DELETE FROM creator_image_assets WHERE user_id=:uid AND id=:aid
        """), {"uid": uid, "aid": asset_id})
    return {"deleted": asset_id}
