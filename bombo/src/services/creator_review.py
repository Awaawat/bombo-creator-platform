"""Account baseline for a fixed age after publication. Compare only prior posts."""
from statistics import median

from sqlalchemy import text


MIN_SAMPLES = 3
MAX_PRIOR = 30


def rate(numerator, denominator):
    if numerator is None or not denominator:
        return None
    return round(float(numerator) / float(denominator) * 100, 4)


def indicators(row):
    actions = [row[key] for key in ('likes', 'favorites', 'comments', 'shares')]
    interactions = None if None in actions else sum(actions)
    measured = row['snapshot_time'] is not None
    return {
        'views': row['views'] if measured else None,
        'followers_gained': row['followers_gained'] if measured else None,
        'follow_rate': rate(row['followers_gained'], row['views']) if measured else None,
        'favorite_rate': rate(row['favorites'], row['views']) if measured else None,
        'interaction_rate': rate(interactions, row['views']) if measured else None,
        'leads': row['leads'] if measured else None,
        'revenue': row['revenue'] if measured else None,
    }


def account_baseline(db, account_id, uid, hours, target):
    # Restrict snapshots to the last tenth of the period. Do not use future
    # snapshots to fill gaps. Manual business events use the full fixed period.
    rows = db.execute(text('''
        WITH candidates AS (
            SELECT p.id, p.published_at, p.published_at + :hours * INTERVAL '1 hour' AS cutoff
            FROM content_publications p
            WHERE p.account_id=:aid AND p.user_id=:uid
              AND (p.id=:pid OR p.published_at < COALESCE(:before, CURRENT_TIMESTAMP))
              AND p.published_at + :hours * INTERVAL '1 hour' <= CURRENT_TIMESTAMP
            ORDER BY p.published_at DESC, p.id DESC LIMIT :lim
        ), events AS (
            SELECT c.id, COUNT(*) FILTER (WHERE e.event_type='valid_lead') AS leads,
                SUM(CASE WHEN e.event_type='refund' THEN -e.amount ELSE e.amount END) AS revenue
            FROM candidates c JOIN business_events e ON e.publication_id=c.id
            WHERE e.user_id=:uid AND e.account_id=:aid AND e.event_time BETWEEN c.published_at AND c.cutoff
            GROUP BY c.id
        )
        SELECT c.id, m.*, COALESCE(e.leads,0) AS leads, COALESCE(e.revenue,0) AS revenue
        FROM candidates c LEFT JOIN events e ON e.id=c.id
        LEFT JOIN LATERAL (
            SELECT snapshot_time, views, followers_gained, likes, favorites, comments, shares
            FROM metric_snapshots WHERE publication_id=c.id
              AND snapshot_time BETWEEN c.cutoff - :hours * INTERVAL '6 minutes' AND c.cutoff
            ORDER BY snapshot_time DESC LIMIT 1
        ) m ON TRUE
    '''), {'aid': account_id, 'uid': uid, 'hours': hours,
           'pid': target['id'] if target else None, 'before': target['published_at'] if target else None,
           'lim': MAX_PRIOR + int(target is not None)}).mappings().all()
    current = None
    prior = []
    for row in rows:
        if target and row['id'] == target['id']:
            current = {'snapshot_time': row['snapshot_time'], **indicators(row)}
        elif len(prior) < MAX_PRIOR:
            prior.append(indicators(row))
    metrics = {}
    for key in ('views', 'followers_gained', 'follow_rate', 'favorite_rate', 'interaction_rate', 'leads', 'revenue'):
        values = [sample[key] for sample in prior if sample[key] is not None]
        metrics[key] = {'count': len(values), 'median': median(values) if len(values) >= MIN_SAMPLES else None}
    return {'hours': hours, 'min_samples': MIN_SAMPLES, 'prior_count': len(prior),
            'current': current, 'metrics': metrics}
