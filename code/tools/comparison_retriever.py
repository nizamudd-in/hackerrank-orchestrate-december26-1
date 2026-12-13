"""A/B test and historical comparison retrieval tool."""

from typing import Any, Dict, List
from models import DeliveryPerformance, MarketingRequest
from tools.db import DatabasePool


def get_completed_ab_tests(
    pool: DatabasePool,
    deliveries: List[DeliveryPerformance],
    req: MarketingRequest,
) -> List[Dict[str, Any]]:
    """Retrieve completed A/B tests involving the case's deliveries as of cutoff."""
    if not deliveries:
        return []
    del_map = {d.delivery_id: d for d in deliveries}
    d_ids = list(del_map.keys())
    placeholders = ",".join("?" for _ in d_ids)

    conn = pool.get("ab_tests")
    comp_rows = conn.execute(
        f"""
        SELECT DISTINCT comparison_id
        FROM ab_tests
        WHERE delivery_id IN ({placeholders})
          AND reported_on <= ?
        ORDER BY comparison_id
        """,
        (*d_ids, req.as_of),
    ).fetchall()

    results: List[Dict[str, Any]] = []
    for cr in comp_rows:
        cid = cr["comparison_id"]
        arm_rows = conn.execute(
            """
            SELECT * FROM ab_tests
            WHERE comparison_id = ? AND reported_on <= ?
            ORDER BY arm_id, delivery_id
            """,
            (cid, req.as_of),
        ).fetchall()

        arms_data: Dict[str, Dict[str, Any]] = {}
        for ar in arm_rows:
            aid = ar["arm_id"]
            did = ar["delivery_id"]
            d = del_map.get(did)
            if aid not in arms_data:
                arms_data[aid] = {
                    "arm_id": aid,
                    "delivery_ids": [],
                    "ad_ids": [],
                    "spend_usd": 0.0,
                    "outcomes": 0,
                    "outcomes_confirmed": True,
                    "sec_num": 0,
                    "sec_den": 0,
                    "sec_confirmed": True,
                    "assignment_method": ar["assignment_method"],
                    "changed_element": ar["changed_element"],
                    "held_fixed": ar["held_fixed"],
                    "reported_on": ar["reported_on"],
                }
            entry = arms_data[aid]
            entry["delivery_ids"].append(did)
            if d:
                if d.ad_id not in entry["ad_ids"]:
                    entry["ad_ids"].append(d.ad_id)
                entry["spend_usd"] += d.spend_usd
                if d.outcome_status == "confirmed" and d.outcome_count is not None:
                    entry["outcomes"] += d.outcome_count
                else:
                    entry["outcomes_confirmed"] = False
                if (
                    d.secondary_status == "confirmed"
                    and d.secondary_numerator is not None
                    and d.secondary_denominator is not None
                ):
                    entry["sec_num"] += d.secondary_numerator
                    entry["sec_den"] += d.secondary_denominator
                else:
                    entry["sec_confirmed"] = False

        results.append(
            {
                "comparison_id": cid,
                "arms": list(arms_data.values()),
                "reported_on": arm_rows[0]["reported_on"] if arm_rows else req.as_of,
            }
        )
    return results
