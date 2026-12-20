"""Account-specific reference snapshots. No external fetch or model invocation."""
import json
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import text


class Preferences(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)
    intent: Literal['inspiration', 'research', 'avoid']
    positive: list[Literal['topic', 'title', 'cover', 'structure', 'tone', 'audience']] = Field(default_factory=list, max_length=6)
    negative: list[Literal['clickbait', 'advertising', 'off_brand', 'visual_noise', 'low_density', 'unreliable']] = Field(default_factory=list, max_length=6)
    note: str = Field('', max_length=1000)

    @model_validator(mode='after')
    def normalize(self):
        object.__setattr__(self, 'positive', list(dict.fromkeys(self.positive)))
        object.__setattr__(self, 'negative', list(dict.fromkeys(self.negative)))
        if self.intent == 'avoid' and not (self.negative or self.note):
            raise ValueError('请说明需要避开的原因')
        return self


def video_card(db, bvid):
    video = db.execute(text('''
        SELECT title, author, channel, view_today, like_count, favorite_count, reply_count
        FROM monitor_pool WHERE bvid=:bvid
    '''), {'bvid': bvid}).mappings().first()
    if video is None:
        video = db.execute(text('''
            SELECT title, author, channel, view_today, like_count, favorite_count, reply_count
            FROM user_monitor_pool WHERE bvid=:bvid
        '''), {'bvid': bvid}).mappings().first()
    if video is None:
        return None
    # Use the fields shown on the video detail page, not the full model response.
    rows = db.execute(text('''
        SELECT analysis_type, result_data FROM ai_cache
        WHERE bvid=:bvid AND analysis_type IN ('content_analysis','cover_analysis')
    '''), {'bvid': bvid})
    cached = {kind: data for kind, data in rows if isinstance(data, dict)}
    content = cached.get('content_analysis', {})
    cover = cached.get('cover_analysis', {})

    def excerpt(value, limit=200):
        return value.strip()[:limit] if isinstance(value, str) and value.strip() else None

    style = cover.get('style')
    return {
        'title': video['title'] or bvid, 'author': video['author'], 'channel': video['channel'],
        'topic': excerpt(content.get('shortTopic')),
        'insight': excerpt(content.get('summaryInsight'), 500),
        'visual_style': excerpt(style.get('overall')) if isinstance(style, dict) else None,
        'metrics': {'views': video['view_today'], 'likes': video['like_count'],
                    'favorites': video['favorite_count'], 'comments': video['reply_count']},
    }


def get_reference(db, account_id, bvid):
    row = db.execute(text('''
        SELECT * FROM creator_references WHERE account_id=:aid
            AND platform='bilibili' AND source_id=:bvid FOR UPDATE
    '''), {'aid': account_id, 'bvid': bvid}).mappings().first()
    if row is None:
        return None
    return dict(row)


def save_reference(db, account_id, bvid, preferences):
    saved = get_reference(db, account_id, bvid)
    card = saved['card'] if saved else video_card(db, bvid)
    if card is None:
        return None
    return db.execute(text('''
        INSERT INTO creator_references (account_id, platform, source_id, card, preferences)
        VALUES (:aid, 'bilibili', :bvid, CAST(:card AS jsonb), CAST(:prefs AS jsonb))
        ON CONFLICT (account_id, platform, source_id) DO UPDATE SET
            preferences=EXCLUDED.preferences, updated_at=CURRENT_TIMESTAMP
        RETURNING *
    '''), {'aid': account_id, 'bvid': bvid, 'card': json.dumps(card, ensure_ascii=False),
           'prefs': preferences.model_dump_json()}).mappings().one()
