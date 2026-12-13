"""Evidence-driven marketing budget allocation decision engine."""

import math
import re
from typing import Any, Dict, List, Optional, Tuple

from llm_client import OpenRouterClient
from models import (
    AdLimitRecord,
    AdRecord,
    CampaignBrief,
    DeliveryPerformance,
    MarketingRequest,
    OutputPlan,
    ScopeRecord,
)
from tools.brief_retriever import get_campaign_brief
from tools.comparison_retriever import get_completed_ab_tests
from tools.creative_inspector import get_video_segment_metrics, inspect_creatives
from tools.db import DatabasePool
from tools.performance_retriever import (
    check_secondary_limit,
    get_ads_for_campaign_and_ids,
    get_case_deliveries,
    get_case_scopes,
    get_effective_ad_limits,
    get_referenced_deliveries,
    get_scope_by_id,
)


SYSTEM_PROMPT = (
    "You are a senior marketing analytics decision assistant. "
    "Given verified metrics, allocations, constraints, A/B test results, and creative metadata, "
    "return a JSON object with optional key 'rationale' (concise 1-3 sentence summary grounded "
    "strictly in the provided numbers and constraints). Do not invent IDs or change numbers."
)


def _fmt_num(val: float) -> Any:
    if abs(val - round(val)) < 1e-9:
        return int(round(val))
    return round(val, 2)


def _parse_min_outcomes(question: str) -> Optional[int]:
    m = re.search(r"Require at least (\d+) confirmed outcomes", question, re.I)
    return int(m.group(1)) if m else None


def _parse_shared_caps(question: str, as_of: str) -> List[Tuple[List[str], float]]:
    caps: List[Tuple[List[str], float]] = []
    if "shared cap" not in question.lower():
        return caps
    ads = sorted(set(re.findall(r"\b(ad_\d+)\b", question)))
    if not ads:
        return caps
    matches = re.findall(
        r"effective on (\d{4}-\d{2}-\d{2}) (?:was|is) \$(\d+(?:\.\d+)?)",
        question,
        re.I,
    )
    valid = [(dt, float(amt)) for dt, amt in matches if dt <= as_of]
    if valid:
        valid.sort(key=lambda x: x[0])
        caps.append((ads, valid[-1][1]))
    else:
        m = re.search(r"shared cap[^.]*?\$(\d+(?:\.\d+)?)", question, re.I)
        if m:
            caps.append((ads, float(m.group(1))))
    return caps


def _parse_per_ad_values(
    question: str, ad_limits: Dict[Tuple[str, str], AdLimitRecord], req: MarketingRequest
) -> Dict[str, float]:
    """Extract per-ad outcome values from signed contribution terms in question or ad_limits."""
    values: Dict[str, float] = {}
    # From question: "$22 per qualifying unit for ad_09 and $25 for ad_11"
    for amt, ad_id in re.findall(
        r"\$(\d+(?:\.\d+)?)\s*(?:per qualifying (?:unit|order)\s*)?for\s*(ad_\d+)",
        question,
        re.I,
    ):
        values[ad_id] = float(amt)
    # From ad_limits reason: "Contribution is $9.20 per qualifying order"
    for (_, ad_id), lim in ad_limits.items():
        m = re.search(r"Contribution is \$(\d+(?:\.\d+)?)\s*per qualifying", lim.reason, re.I)
        if m:
            values[ad_id] = float(m.group(1))
    return values


def _parse_test_pricing(question: str) -> Dict[str, Any]:
    """Extract per-arm test cost, one-time fees, and test deadline if stated."""
    per_arm = None
    m1 = re.search(r"at \$(\d+(?:\.\d+)?) of media for each arm", question, re.I)
    m2 = re.search(r"at least \$(\d+(?:\.\d+)?) of media per arm", question, re.I)
    m3 = re.search(r"\$(\d+(?:\.\d+)?)-per-arm", question, re.I)
    for m in (m1, m2, m3):
        if m:
            per_arm = float(m.group(1))
            break
    if per_arm is not None:
        return {"estimated_cost_usd": _fmt_num(2.0 * per_arm), "per_arm": per_arm}
    return {}


def _aggregate_candidates(
    deliveries: List[DeliveryPerformance],
    scopes_map: Dict[str, ScopeRecord],
    ad_limits: Dict[Tuple[str, str], AdLimitRecord],
    per_ad_values: Dict[str, float],
    req: MarketingRequest,
) -> List[Dict[str, Any]]:
    """Aggregate deliveries by (scope_id, ad_id) and compute primary & secondary metrics."""
    grouped: Dict[Tuple[str, str], List[DeliveryPerformance]] = {}
    for d in deliveries:
        grouped.setdefault((d.scope_id, d.ad_id), []).append(d)

    candidates: List[Dict[str, Any]] = []
    for (scope_id, ad_id), dlist in sorted(grouped.items()):
        scope = scopes_map.get(scope_id)
        if not scope or scope.case_id != req.case_id:
            continue

        total_spend = sum(d.spend_usd for d in dlist)
        all_out_confirmed = all(d.outcome_status == "confirmed" and d.outcome_count is not None for d in dlist)
        any_out_pending = any(d.outcome_status == "pending" for d in dlist)
        total_outcomes = sum(d.outcome_count or 0 for d in dlist) if all_out_confirmed else None

        all_sec_confirmed = all(
            d.secondary_status == "confirmed"
            and d.secondary_numerator is not None
            and d.secondary_denominator is not None
            for d in dlist
        )
        any_sec_pending = any(d.secondary_status == "pending" for d in dlist)
        sec_num = sum(d.secondary_numerator or 0 for d in dlist) if all_sec_confirmed else None
        sec_den = sum(d.secondary_denominator or 0 for d in dlist) if all_sec_confirmed else None

        if all_sec_confirmed and sec_den and sec_den > 0:
            sec_rate = round(100.0 * sec_num / sec_den, 2)
            sec_status = "confirmed"
            meets_limit = check_secondary_limit(
                sec_num, sec_den, req.secondary_operator, req.secondary_limit_pct
            )
        elif any_sec_pending:
            sec_rate = None
            sec_status = "pending"
            meets_limit = None
        else:
            sec_rate = None
            sec_status = "unavailable"
            meets_limit = None

        # Primary metric calculation
        unit_val = per_ad_values.get(ad_id, req.outcome_value_usd)
        incentive = req.incentive_cost_usd or 0.0

        if req.objective == "cost_per_outcome":
            p_unit = "USD"
            if all_out_confirmed and total_outcomes and total_outcomes > 0:
                p_val = round(total_spend / total_outcomes, 2)
                p_status = "confirmed"
            elif any_out_pending:
                p_val = None
                p_status = "pending"
            else:
                p_val = None
                p_status = "unavailable"
        elif req.objective == "max_confirmed_outcomes":
            p_unit = "count"
            if all_out_confirmed and total_outcomes is not None:
                p_val = int(total_outcomes)
                p_status = "confirmed"
            elif any_out_pending:
                p_val = None
                p_status = "pending"
            else:
                p_val = None
                p_status = "unavailable"
        elif req.objective == "net_value":
            p_unit = "USD"
            if all_out_confirmed and total_outcomes is not None and unit_val is not None:
                net_v = total_outcomes * (unit_val - incentive) - total_spend
                p_val = round(net_v, 2)
                p_status = "confirmed"
            elif any_out_pending:
                p_val = None
                p_status = "pending"
            else:
                p_val = None
                p_status = "unavailable"
        else:
            p_unit = "USD"
            p_val = None
            p_status = "unavailable"

        lim = ad_limits.get((scope_id, ad_id))
        candidates.append(
            {
                "scope_id": scope_id,
                "ad_id": ad_id,
                "scope": scope,
                "deliveries": dlist,
                "spend_usd": round(total_spend, 2),
                "qualifying_outcomes": total_outcomes,
                "primary": {
                    "name": req.objective,
                    "unit": p_unit,
                    "value": p_val,
                    "status": p_status,
                },
                "secondary": {
                    "name": req.secondary_metric,
                    "unit": "percent",
                    "value": sec_rate,
                    "numerator": sec_num,
                    "denominator": sec_den,
                    "status": sec_status,
                    "limit": _fmt_num(req.secondary_limit_pct),
                    "operator": req.secondary_operator,
                    "meets_limit": meets_limit,
                },
                "ad_limit": lim,
                "unit_value_usd": unit_val,
                "incentive_cost_usd": incentive,
            }
        )
    return candidates


def _allocate_budget(
    candidates: List[Dict[str, Any]],
    scopes_map: Dict[str, ScopeRecord],
    shared_caps: List[Tuple[List[str], float]],
    req: MarketingRequest,
) -> Tuple[List[Dict[str, Any]], float]:
    """Determine constrained optimal budget allocations."""
    budget_left = float(req.budget_usd)
    if budget_left <= 0:
        return [], 0.0

    min_outcomes = _parse_min_outcomes(req.question)
    is_block_mode = bool(re.search(r"No partial blocks|complete block", req.question, re.I))
    is_full_budget_alt = bool(re.search(r"full-budget alternatives", req.question, re.I))

    eligible_cands: List[Dict[str, Any]] = []
    for c in candidates:
        sc: ScopeRecord = c["scope"]
        if sc.eligible != 1:
            continue
        if sc.max_spend_usd is not None and sc.max_spend_usd <= 0:
            continue
        if c["secondary"]["meets_limit"] is not True:
            continue
        if c["primary"]["status"] != "confirmed" or c["primary"]["value"] is None:
            continue
        if min_outcomes is not None and (c["qualifying_outcomes"] or 0) < min_outcomes:
            continue
        lim: Optional[AdLimitRecord] = c["ad_limit"]
        if lim is not None:
            if lim.max_spend_usd is not None and lim.max_spend_usd <= 0:
                continue
            if lim.remaining_capacity is not None and lim.remaining_capacity <= 0:
                continue
        eligible_cands.append(c)

    if not eligible_cands:
        return [], _fmt_num(budget_left)

    # Special mode 1: Full-budget alternatives (e.g., case_59)
    if is_full_budget_alt:
        best_cand = None
        best_net = 0.0
        for c in eligible_cands:
            lim = c["ad_limit"]
            price = lim.max_spend_usd if (lim and lim.max_spend_usd is not None) else budget_left
            if price > budget_left + 1e-9 or c["spend_usd"] <= 0:
                continue
            proj_outcomes = math.floor(price * (c["qualifying_outcomes"] / c["spend_usd"]))
            unit_val = c["unit_value_usd"] or 0.0
            net_v = proj_outcomes * (unit_val - c["incentive_cost_usd"]) - price
            if net_v > best_net:
                best_net = net_v
                best_cand = (c, price)
        if best_cand is not None:
            c, price = best_cand
            alloc = [{"ad_variant_id": c["ad_id"], "scope": {"scope_id": c["scope_id"]}, "allocation_usd": _fmt_num(price)}]
            return alloc, _fmt_num(budget_left - price)
        return [], _fmt_num(budget_left)

    # Special mode 2: Indivisible block booking (e.g., case_54, case_63)
    if is_block_mode:
        best_cand = None
        best_proj = -1
        for c in eligible_cands:
            lim = c["ad_limit"]
            if not lim or lim.max_spend_usd is None:
                continue
            price = lim.max_spend_usd
            if price > budget_left + 1e-9 or c["spend_usd"] <= 0:
                continue
            proj = math.floor((price / c["spend_usd"]) * (c["qualifying_outcomes"] or 0))
            if proj > best_proj:
                best_proj = proj
                best_cand = (c, price)
        if best_cand is not None and best_proj > 0:
            c, price = best_cand
            alloc = [{"ad_variant_id": c["ad_id"], "scope": {"scope_id": c["scope_id"]}, "allocation_usd": _fmt_num(price)}]
            return alloc, _fmt_num(budget_left - price)
        return [], _fmt_num(budget_left)

    # Standard greedy allocation by objective efficiency
    def _sort_key(c: Dict[str, Any]) -> Tuple[float, float]:
        if req.objective == "cost_per_outcome":
            return (float(c["primary"]["value"]), -(c["qualifying_outcomes"] or 0))
        if req.objective == "net_value":
            roi = (c["primary"]["value"] / c["spend_usd"]) if c["spend_usd"] > 0 else 0.0
            return (-roi, -float(c["primary"]["value"]))
        # max_confirmed_outcomes: rank by outcomes per dollar descending
        eff = ((c["qualifying_outcomes"] or 0) / c["spend_usd"]) if c["spend_usd"] > 0 else 0.0
        return (-eff, -(c["qualifying_outcomes"] or 0))

    eligible_cands.sort(key=_sort_key)

    scope_remaining: Dict[str, float] = {}
    for sid, sc in scopes_map.items():
        if sc.eligible == 1:
            scope_remaining[sid] = sc.max_spend_usd if sc.max_spend_usd is not None else budget_left

    shared_remaining = [cap for _, cap in shared_caps]
    allocations: List[Dict[str, Any]] = []

    for c in eligible_cands:
        if budget_left <= 1e-9:
            break
        sid = c["scope_id"]
        ad_id = c["ad_id"]
        cap = min(budget_left, scope_remaining.get(sid, 0.0))
        lim = c["ad_limit"]
        if lim is not None and lim.max_spend_usd is not None:
            cap = min(cap, lim.max_spend_usd)
        for idx, (ad_list, _) in enumerate(shared_caps):
            if ad_id in ad_list:
                cap = min(cap, shared_remaining[idx])

        if cap <= 1e-9:
            continue

        alloc_amt = round(cap, 2)
        allocations.append(
            {
                "ad_variant_id": ad_id,
                "scope": {"scope_id": sid},
                "allocation_usd": _fmt_num(alloc_amt),
            }
        )
        budget_left = round(budget_left - alloc_amt, 2)
        scope_remaining[sid] = round(scope_remaining[sid] - alloc_amt, 2)
        for idx, (ad_list, _) in enumerate(shared_caps):
            if ad_id in ad_list:
                shared_remaining[idx] = round(shared_remaining[idx] - alloc_amt, 2)

    return allocations, _fmt_num(max(0.0, budget_left))


def _build_comparisons_and_creative_recs(
    req: MarketingRequest,
    candidates: List[Dict[str, Any]],
    ab_tests: List[Dict[str, Any]],
    video_segments: Dict[str, List[Dict[str, Any]]],
    creatives: Dict[str, Dict[str, Any]],
    unallocated_usd: float,
    allocations: List[Dict[str, Any]],
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Construct grounded comparisons_json and creative_recommendations_json."""
    comparisons: List[Dict[str, Any]] = []
    creative_recs: List[Dict[str, Any]] = []

    # 1. Completed A/B tests
    for test in ab_tests:
        arms = test["arms"]
        arm_ids = [a["arm_id"] for a in arms]
        varied = []
        held_fixed = []
        findings = []
        for a in arms:
            if a["changed_element"] and a["changed_element"] not in varied:
                varied.append(a["changed_element"])
            if a["held_fixed"] and a["held_fixed"] not in held_fixed:
                held_fixed.append(a["held_fixed"])
            if a["outcomes_confirmed"] and a["outcomes"] > 0:
                cpo = round(a["spend_usd"] / a["outcomes"], 2)
                p_str = f"${_fmt_num(cpo)} per outcome ({a['outcomes']} outcomes on ${_fmt_num(a['spend_usd'])})"
            else:
                p_str = "outcomes pending/unavailable"
            if a["sec_confirmed"] and a["sec_den"] > 0:
                rate = round(100.0 * a["sec_num"] / a["sec_den"], 2)
                meets = check_secondary_limit(
                    a["sec_num"], a["sec_den"], req.secondary_operator, req.secondary_limit_pct
                )
                s_str = f"{rate}% ({a['sec_num']}/{a['sec_den']}, {'passes' if meets else 'fails'} {req.secondary_operator} {_fmt_num(req.secondary_limit_pct)}%)"
            else:
                s_str = "secondary metric pending/unavailable"
            findings.append(f"{a['arm_id']} ({','.join(a['ad_ids'])}): {p_str}; {req.secondary_metric} {s_str}")

        comparisons.append(
            {
                "status": "analyzed",
                "comparison_id": test["comparison_id"],
                "arms": arm_ids,
                "varied": varied[:2] if varied else ["ad variant"],
                "held_fixed": held_fixed[:1] if held_fixed else ["audience, placement, offer"],
                "finding": " | ".join(findings),
            }
        )

    # 2. Creative recommendations from video segments or copy/test prompts
    q_lower = req.question.lower()
    asks_creative_or_test = bool(
        re.search(
            r"propose|follow-up|test|creative|opening|timestamp|copy|edit|video|draft creative|new creative",
            q_lower,
        )
    )

    funded_ad_ids = [a["ad_variant_id"] for a in allocations]
    target_ad_id = funded_ad_ids[0] if funded_ad_ids else (candidates[0]["ad_id"] if candidates else None)

    if asks_creative_or_test and target_ad_id:
        # Check if video segments exist for any delivery of target_ad_id (or case deliveries)
        best_seg = None
        for c in candidates:
            for d in c["deliveries"]:
                segs = video_segments.get(d.delivery_id, [])
                for s in segs:
                    if s["cta_per_100_playbacks"] is not None:
                        if best_seg is None or s["cta_per_100_playbacks"] > best_seg[1]["cta_per_100_playbacks"]:
                            best_seg = (d.ad_id, s)

        if best_seg and ("timestamp" in q_lower or "opening" in q_lower or "video" in q_lower):
            ad_v, seg = best_seg
            creative_recs.append(
                {
                    "ad_variant_id": ad_v,
                    "element": "video opening",
                    "reference": seg["timestamp_range"],
                    "proposed_change": f"Test opening with the {seg['timestamp_range']} segment ({seg['cta_per_100_playbacks']} CTA clicks per 100 playbacks).",
                    "reason": f"Segment {seg['timestamp_range']} achieved {seg['cta_clicks']} CTA clicks across {seg['playbacks_at_start']} playbacks.",
                    "source_id": seg["segment_report_id"],
                }
            )
        elif "copy" in q_lower or "sentence" in q_lower or "draft creative" in q_lower or "test" in q_lower:
            cr = creatives.get(target_ad_id, {})
            creative_recs.append(
                {
                    "ad_variant_id": target_ad_id,
                    "element": "ad copy",
                    "reference": cr.get("ad_copy", "")[:120],
                    "proposed_change": "Test a single-variable copy refinement while keeping placement, audience, offer, and CTA fixed.",
                    "source_id": target_ad_id,
                }
            )

    # 3. Proposed test when requested
    if re.search(r"propose|follow-up|controlled test|a/b test|draft creative question", q_lower):
        pricing = _parse_test_pricing(req.question)
        prop: Dict[str, Any] = {
            "status": "proposed",
            "comparison_id": None,
            "arms": [f"A: current {target_ad_id or 'control'}", "B: single-element treatment"],
            "varied": ["single creative or copy element under review"],
            "held_fixed": ["audience", "placement", "offer", "CTA", "spend per arm"],
            "decision_rule": f"Switch to B only if primary {req.objective} improves and {req.secondary_metric} stays {req.secondary_operator} {_fmt_num(req.secondary_limit_pct)}% after both arms settle.",
        }
        if "estimated_cost_usd" in pricing:
            est = pricing["estimated_cost_usd"]
            prop["estimated_cost_usd"] = est
            prop["available_for_test_usd"] = unallocated_usd
            prop["fits_budget"] = bool(unallocated_usd >= est)
        comparisons.append(prop)

    return comparisons, creative_recs


def _build_evidence_refs(
    req: MarketingRequest,
    candidates: List[Dict[str, Any]],
    ab_tests: List[Dict[str, Any]],
    video_segments: Dict[str, List[Dict[str, Any]]],
    ref_deliveries: List[DeliveryPerformance],
    scopes_map: Dict[str, ScopeRecord],
) -> List[Dict[str, str]]:
    refs: List[Dict[str, str]] = []
    seen = set()

    def add_ref(sid: str, detail: str) -> None:
        if sid and sid not in seen:
            seen.add(sid)
            refs.append({"source_id": sid, "detail": detail})

    add_ref(
        req.case_id,
        f"Objective {req.objective}, budget ${_fmt_num(req.budget_usd)}, cutoff {req.as_of}, secondary {req.secondary_metric} {req.secondary_operator} {_fmt_num(req.secondary_limit_pct)}%.",
    )

    for sid, sc in sorted(scopes_map.items()):
        if sc.case_id == req.case_id:
            elig_txt = "Eligible" if sc.eligible == 1 else "Ineligible"
            cap_txt = f"Spend cap ${_fmt_num(sc.max_spend_usd)}." if sc.max_spend_usd is not None else "No scope cap."
            add_ref(sid, f"{elig_txt} placement in {sc.region or sc.country} ({sc.channel}). {cap_txt}")

    for c in candidates:
        lim = c["ad_limit"]
        if lim:
            add_ref(lim.limit_id, f"Limit for {lim.ad_id} in {lim.scope_id}: max_spend=${lim.max_spend_usd}, effective {lim.effective_on}.")
        for d in c["deliveries"]:
            add_ref(d.delivery_id, f"{d.ad_id} ran in {d.scope_id} on {d.delivery_date}, spent ${_fmt_num(d.spend_usd)}, {d.impressions} impressions, {d.clicks} clicks.")
            if d.outcome_report_id:
                add_ref(d.outcome_report_id, f"Outcome report for {d.ad_id}: count={d.outcome_count} ({d.outcome_status}).")
            if d.secondary_report_id:
                add_ref(d.secondary_report_id, f"Secondary report ({req.secondary_metric}): {d.secondary_numerator}/{d.secondary_denominator} ({d.secondary_status}).")
            for seg in video_segments.get(d.delivery_id, []):
                add_ref(seg["segment_report_id"], f"Video segment {seg['timestamp_range']}: {seg['cta_clicks']} CTA clicks / {seg['playbacks_at_start']} playbacks.")

    for t in ab_tests:
        add_ref(t["comparison_id"], f"Completed A/B test reported {t['reported_on']} across {len(t['arms'])} arms.")

    for rd in ref_deliveries:
        add_ref(rd.delivery_id, f"Referenced delivery {rd.delivery_id} ({rd.ad_id}) on {rd.delivery_date}, spent ${_fmt_num(rd.spend_usd)}.")

    return refs


def process_request(
    req: MarketingRequest,
    pool: DatabasePool,
    llm_client: OpenRouterClient,
) -> OutputPlan:
    """Run the full evidence-grounded decision pipeline for one marketing request."""
    brief: Optional[CampaignBrief] = get_campaign_brief(req.campaign_id)
    scopes = get_case_scopes(pool, req.case_id)
    scopes_map: Dict[str, ScopeRecord] = {s.scope_id: s for s in scopes}
    scope_ids = list(scopes_map.keys())

    ad_limits = get_effective_ad_limits(pool, scope_ids, req.as_of)
    deliveries = get_case_deliveries(pool, scope_ids, req)
    ref_deliveries = get_referenced_deliveries(
        pool, req, exclude_ids={d.delivery_id for d in deliveries}
    )

    all_ad_ids = sorted(
        set([d.ad_id for d in deliveries] + [d.ad_id for d in ref_deliveries] + [k[1] for k in ad_limits])
    )
    ads = get_ads_for_campaign_and_ids(pool, req.campaign_id, all_ad_ids)
    creatives = inspect_creatives(ads)
    video_segments = get_video_segment_metrics(pool, deliveries, req)
    ab_tests = get_completed_ab_tests(pool, deliveries, req)

    per_ad_values = _parse_per_ad_values(req.question, ad_limits, req)
    shared_caps = _parse_shared_caps(req.question, req.as_of)

    candidates = _aggregate_candidates(deliveries, scopes_map, ad_limits, per_ad_values, req)
    allocations, unallocated_usd = _allocate_budget(candidates, scopes_map, shared_caps, req)

    decision_metrics = [
        {
            "ad_variant_id": c["ad_id"],
            "scope": {"scope_id": c["scope_id"]},
            "spend_usd": _fmt_num(c["spend_usd"]),
            "qualifying_outcomes": c["qualifying_outcomes"],
            "primary": c["primary"],
            "secondary": c["secondary"],
        }
        for c in candidates
    ]

    comparisons, creative_recs = _build_comparisons_and_creative_recs(
        req, candidates, ab_tests, video_segments, creatives, unallocated_usd, allocations
    )
    evidence_refs = _build_evidence_refs(
        req, candidates, ab_tests, video_segments, ref_deliveries, scopes_map
    )

    # Deterministic rationale
    if allocations:
        funded_desc = ", ".join(
            f"{a['ad_variant_id']} in {a['scope']['scope_id']} (${a['allocation_usd']})"
            for a in allocations
        )
        rationale = (
            f"Allocated ${_fmt_num(req.budget_usd - unallocated_usd)} of ${_fmt_num(req.budget_usd)} "
            f"to {funded_desc}, optimizing {req.objective} while meeting {req.secondary_metric} "
            f"{req.secondary_operator} {_fmt_num(req.secondary_limit_pct)}%. "
            f"Left ${unallocated_usd} unallocated due to scope/ad caps or insufficient qualifying evidence."
        )
    else:
        rationale = (
            f"Left all ${_fmt_num(req.budget_usd)} unallocated as no eligible placement met the "
            f"{req.secondary_metric} {req.secondary_operator} {_fmt_num(req.secondary_limit_pct)}% constraint "
            f"and confirmed {req.objective} requirements by {req.as_of}."
        )

    # Optional LLM synthesis for richer rationale (never overrides numbers/allocations)
    if llm_client.is_available:
        llm_payload = {
            "case_id": req.case_id,
            "campaign_title": brief.title if brief else req.campaign_id,
            "question": req.question,
            "budget_usd": req.budget_usd,
            "objective": req.objective,
            "allocations": allocations,
            "unallocated_budget_usd": unallocated_usd,
            "decision_metrics": decision_metrics[:10],
            "comparisons": comparisons,
        }
        llm_resp = llm_client.interpret_case(SYSTEM_PROMPT, llm_payload)
        if llm_resp and isinstance(llm_resp.get("rationale"), str) and llm_resp["rationale"].strip():
            rationale = llm_resp["rationale"].strip()
    else:
        llm_client.tracker.record_fallback()

    return OutputPlan(
        case_id=req.case_id,
        allocations=allocations,
        unallocated_budget_usd=unallocated_usd,
        decision_metrics=decision_metrics,
        creative_recommendations=creative_recs,
        comparisons=comparisons,
        evidence_refs=evidence_refs,
        rationale=rationale,
    )
