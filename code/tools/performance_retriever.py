"""Performance, scope, ad-limit, and delivery retrieval tools with strict as_of cutoff."""

import re
from typing import Dict, List, Optional, Tuple

from models import (
    AdLimitRecord,
    AdRecord,
    DeliveryPerformance,
    MarketingRequest,
    ScopeRecord,
)
from tools.db import DatabasePool


def check_secondary_limit(
    numerator: Optional[int],
    denominator: Optional[int],
    operator: str,
    limit_pct: float,
) -> Optional[bool]:
    """Evaluate whether a secondary metric meets the client's threshold."""
    if numerator is None or denominator is None or denominator <= 0:
        return None
    exact_pct = 100.0 * numerator / denominator
    if operator == "<=":
        return exact_pct <= limit_pct + 1e-9
    if operator == "<":
        return exact_pct < limit_pct - 1e-9
    if operator == ">=":
        return exact_pct >= limit_pct - 1e-9
    if operator == ">":
        return exact_pct > limit_pct + 1e-9
    return None


def get_case_scopes(pool: DatabasePool, case_id: str) -> List[ScopeRecord]:
    """Retrieve all scopes (eligible and ineligible) associated with a case_id."""
    conn = pool.get("case_scopes")
    rows = conn.execute(
        "SELECT * FROM case_scopes WHERE case_id = ? ORDER BY scope_id",
        (case_id,),
    ).fetchall()
    return [ScopeRecord(**dict(r)) for r in rows]


def get_scope_by_id(pool: DatabasePool, scope_id: str) -> Optional[ScopeRecord]:
    conn = pool.get("case_scopes")
    row = conn.execute(
        "SELECT * FROM case_scopes WHERE scope_id = ?", (scope_id,)
    ).fetchone()
    return ScopeRecord(**dict(row)) if row else None


def get_effective_ad_limits(
    pool: DatabasePool, scope_ids: List[str], as_of: str
) -> Dict[Tuple[str, str], AdLimitRecord]:
    """Retrieve latest effective ad limits per (scope_id, ad_id) as of cutoff."""
    if not scope_ids:
        return {}
    conn = pool.get("ad_limits")
    placeholders = ",".join("?" for _ in scope_ids)
    rows = conn.execute(
        f"""
        SELECT * FROM ad_limits
        WHERE scope_id IN ({placeholders})
          AND effective_on <= ?
          AND reported_on <= ?
        ORDER BY effective_on DESC, reported_on DESC, limit_id DESC
        """,
        (*scope_ids, as_of, as_of),
    ).fetchall()
    limits: Dict[Tuple[str, str], AdLimitRecord] = {}
    for r in rows:
        key = (r["scope_id"], r["ad_id"])
        if key not in limits:
            limits[key] = AdLimitRecord(**dict(r))
    return limits


def get_ads_for_campaign_and_ids(
    pool: DatabasePool, campaign_id: str, ad_ids: List[str]
) -> Dict[str, AdRecord]:
    """Retrieve ad catalog records for a campaign and any referenced ad IDs."""
    conn = pool.get("ads")
    ads: Dict[str, AdRecord] = {}
    for r in conn.execute(
        "SELECT * FROM ads WHERE campaign_id = ?", (campaign_id,)
    ).fetchall():
        ads[r["ad_id"]] = AdRecord(
            ad_id=r["ad_id"],
            campaign_id=r["campaign_id"],
            ad_copy=r["ad_copy"] or "",
            cta=r["cta"] or "",
            media_path=r["media_path"] or "",
            ad_source=r["ad_source"],
            brand=r["brand"],
        )
    missing = [aid for aid in ad_ids if aid not in ads]
    if missing:
        placeholders = ",".join("?" for _ in missing)
        for r in conn.execute(
            f"SELECT * FROM ads WHERE ad_id IN ({placeholders})", missing
        ).fetchall():
            ads[r["ad_id"]] = AdRecord(
                ad_id=r["ad_id"],
                campaign_id=r["campaign_id"],
                ad_copy=r["ad_copy"] or "",
                cta=r["cta"] or "",
                media_path=r["media_path"] or "",
                ad_source=r["ad_source"],
                brand=r["brand"],
            )
    return ads


def _enrich_deliveries(
    pool: DatabasePool,
    delivery_rows: List,
    req: MarketingRequest,
) -> List[DeliveryPerformance]:
    if not delivery_rows:
        return []
    d_ids = [r["delivery_id"] for r in delivery_rows]
    placeholders = ",".join("?" for _ in d_ids)

    out_conn = pool.get("outcome_reports")
    out_rows = out_conn.execute(
        f"""
        SELECT * FROM outcome_reports
        WHERE delivery_id IN ({placeholders})
          AND event = ?
          AND reported_on <= ?
        ORDER BY reported_on DESC, report_id DESC
        """,
        (*d_ids, req.success_event, req.as_of),
    ).fetchall()
    latest_out: Dict[str, dict] = {}
    for r in out_rows:
        if r["delivery_id"] not in latest_out:
            latest_out[r["delivery_id"]] = dict(r)

    sec_conn = pool.get("secondary_reports")
    sec_rows = sec_conn.execute(
        f"""
        SELECT * FROM secondary_reports
        WHERE delivery_id IN ({placeholders})
          AND metric = ?
          AND reported_on <= ?
        ORDER BY reported_on DESC, report_id DESC
        """,
        (*d_ids, req.secondary_metric, req.as_of),
    ).fetchall()
    latest_sec: Dict[str, dict] = {}
    for r in sec_rows:
        if r["delivery_id"] not in latest_sec:
            latest_sec[r["delivery_id"]] = dict(r)

    results: List[DeliveryPerformance] = []
    for d in delivery_rows:
        did = d["delivery_id"]
        o = latest_out.get(did)
        s = latest_sec.get(did)

        o_count = o["count"] if o else None
        o_settles = o["settles_on"] if o else None
        if o_count is not None:
            o_status = "confirmed"
        elif o_settles is not None:
            o_status = "pending"
        else:
            o_status = "unavailable"

        s_num = s["numerator"] if s else None
        s_den = s["denominator"] if s else None
        s_settles = s["settles_on"] if s else None
        if s_num is not None and s_den is not None and s_den > 0:
            s_rate = round(100.0 * s_num / s_den, 2)
            s_status = "confirmed"
            meets = check_secondary_limit(
                s_num, s_den, req.secondary_operator, req.secondary_limit_pct
            )
        elif s_settles is not None:
            s_rate = None
            s_status = "pending"
            meets = None
        else:
            s_rate = None
            s_status = "unavailable"
            meets = None

        results.append(
            DeliveryPerformance(
                delivery_id=did,
                scope_id=d["scope_id"],
                ad_id=d["ad_id"],
                delivery_date=d["delivery_date"],
                impressions=d["impressions"],
                clicks=d["clicks"],
                interactions=d["interactions"],
                video_starts=d["video_starts"],
                spend_usd=float(d["spend_usd"]),
                outcome_report_id=o["report_id"] if o else None,
                outcome_count=o_count,
                outcome_status=o_status,
                outcome_reported_on=o["reported_on"] if o else None,
                outcome_settles_on=o_settles,
                measurement_definition=o["measurement_definition"] if o else None,
                secondary_report_id=s["report_id"] if s else None,
                secondary_numerator=s_num,
                secondary_denominator=s_den,
                secondary_window_days=s["window_days"] if s else None,
                secondary_rate_pct=s_rate,
                secondary_status=s_status,
                secondary_reported_on=s["reported_on"] if s else None,
                secondary_settles_on=s_settles,
                meets_secondary_limit=meets,
            )
        )
    return results


def get_case_deliveries(
    pool: DatabasePool, scope_ids: List[str], req: MarketingRequest
) -> List[DeliveryPerformance]:
    """Retrieve all deliveries for the case's scopes up to as_of, enriched with outcomes & secondary metrics."""
    if not scope_ids:
        return []
    del_conn = pool.get("delivery_report")
    placeholders = ",".join("?" for _ in scope_ids)
    rows = del_conn.execute(
        f"""
        SELECT * FROM delivery_report
        WHERE scope_id IN ({placeholders})
          AND delivery_date <= ?
        ORDER BY delivery_id
        """,
        (*scope_ids, req.as_of),
    ).fetchall()
    return _enrich_deliveries(pool, rows, req)


def get_referenced_deliveries(
    pool: DatabasePool, req: MarketingRequest, exclude_ids: set
) -> List[DeliveryPerformance]:
    """Retrieve any delivery_XXXX explicitly cited in the request question (e.g. peer benchmarks)."""
    refs = re.findall(r"\b(delivery_\d+)\b", req.question)
    refs = [r for r in dict.fromkeys(refs) if r not in exclude_ids]
    if not refs:
        return []
    del_conn = pool.get("delivery_report")
    placeholders = ",".join("?" for _ in refs)
    rows = del_conn.execute(
        f"""
        SELECT * FROM delivery_report
        WHERE delivery_id IN ({placeholders})
          AND delivery_date <= ?
        """,
        (*refs, req.as_of),
    ).fetchall()
    return _enrich_deliveries(pool, rows, req)
