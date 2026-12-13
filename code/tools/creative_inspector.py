"""Creative copy, media metadata, and video segment inspection tools."""

from typing import Any, Dict, List
from config import DATASET_DIR
from models import AdRecord, DeliveryPerformance, MarketingRequest
from tools.db import DatabasePool


def _ms_to_mmss(ms: int) -> str:
    secs = ms // 1000
    return f"{secs // 60:02d}:{secs % 60:02d}"


def get_video_segment_metrics(
    pool: DatabasePool,
    deliveries: List[DeliveryPerformance],
    req: MarketingRequest,
) -> Dict[str, List[Dict[str, Any]]]:
    """Retrieve video segment engagement metrics per delivery_id as of cutoff."""
    if not deliveries:
        return {}
    d_ids = [d.delivery_id for d in deliveries]
    placeholders = ",".join("?" for _ in d_ids)
    conn = pool.get("video_segment_metrics")
    rows = conn.execute(
        f"""
        SELECT * FROM video_segment_metrics
        WHERE delivery_id IN ({placeholders})
          AND reported_on <= ?
        ORDER BY delivery_id, segment_start_ms
        """,
        (*d_ids, req.as_of),
    ).fetchall()

    by_delivery: Dict[str, List[Dict[str, Any]]] = {}
    for r in rows:
        p_start = r["playbacks_at_start"]
        p_end = r["playbacks_at_end"]
        cta = r["cta_clicks"]
        cta_per_100 = round(100.0 * cta / p_start, 2) if (cta is not None and p_start > 0) else None
        retention_pct = round(100.0 * p_end / p_start, 2) if p_start > 0 else None
        entry = {
            "segment_report_id": r["segment_report_id"],
            "delivery_id": r["delivery_id"],
            "segment_start_ms": r["segment_start_ms"],
            "segment_end_ms": r["segment_end_ms"],
            "timestamp_range": f"{_ms_to_mmss(r['segment_start_ms'])}–{_ms_to_mmss(r['segment_end_ms'])}",
            "playbacks_at_start": p_start,
            "playbacks_at_end": p_end,
            "retention_pct": retention_pct,
            "cta_clicks": cta,
            "cta_per_100_playbacks": cta_per_100,
            "reported_on": r["reported_on"],
        }
        by_delivery.setdefault(r["delivery_id"], []).append(entry)
    return by_delivery


def inspect_creatives(ads: Dict[str, AdRecord]) -> Dict[str, Dict[str, Any]]:
    """Inspect ad copy, CTA, and local media file metadata for each ad."""
    inspected: Dict[str, Dict[str, Any]] = {}
    for ad_id, ad in ads.items():
        media_rel = ad.media_path
        media_type = "text_only"
        file_exists = False
        file_size_bytes = 0
        if media_rel:
            full_path = DATASET_DIR / media_rel
            file_exists = full_path.exists()
            if file_exists:
                file_size_bytes = full_path.stat().st_size
            lower = media_rel.lower()
            if lower.endswith((".mp4", ".mov", ".webm")):
                media_type = "video"
            elif lower.endswith((".jpg", ".jpeg", ".png", ".webp")):
                media_type = "image"
            else:
                media_type = "other"

        inspected[ad_id] = {
            "ad_id": ad_id,
            "ad_source": ad.ad_source,
            "brand": ad.brand,
            "ad_copy": ad.ad_copy,
            "cta": ad.cta,
            "media_path": media_rel,
            "media_type": media_type,
            "media_file_exists": file_exists,
            "media_file_size_bytes": file_size_bytes,
        }
    return inspected
