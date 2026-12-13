"""Comprehensive evaluator for the HackerRank Orchestrate December 2026 agent."""

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Set

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import (
    CACHE_DIR,
    EVALUATION_JSON,
    EVALUATION_MD,
    MARKETING_REQUESTS_CSV,
    OUTPUT_COLUMNS,
    OUTPUT_CSV,
    SAMPLE_REQUESTS_CSV,
)
from tools.brief_retriever import load_marketing_requests
from tools.db import DatabasePool
from tools.performance_retriever import get_case_scopes, get_effective_ad_limits


def _load_valid_source_ids(pool: DatabasePool) -> Dict[str, str]:
    """Build a lookup of all valid source IDs -> reported_on/date for cutoff & existence checks."""
    valid: Dict[str, str] = {}
    for r in pool.get("case_scopes").execute("SELECT scope_id FROM case_scopes"):
        valid[r["scope_id"]] = ""
    for r in pool.get("ads").execute("SELECT ad_id FROM ads"):
        valid[r["ad_id"]] = ""
    for r in pool.get("delivery_report").execute("SELECT delivery_id, delivery_date FROM delivery_report"):
        valid[r["delivery_id"]] = r["delivery_date"]
    for r in pool.get("outcome_reports").execute("SELECT report_id, reported_on FROM outcome_reports"):
        valid[r["report_id"]] = r["reported_on"]
    for r in pool.get("secondary_reports").execute("SELECT report_id, reported_on FROM secondary_reports"):
        valid[r["report_id"]] = r["reported_on"]
    for r in pool.get("ad_limits").execute("SELECT limit_id, reported_on FROM ad_limits"):
        valid[r["limit_id"]] = r["reported_on"]
    for r in pool.get("ab_tests").execute("SELECT DISTINCT comparison_id, reported_on FROM ab_tests"):
        valid[r["comparison_id"]] = r["reported_on"]
    for r in pool.get("video_segment_metrics").execute("SELECT segment_report_id, reported_on FROM video_segment_metrics"):
        valid[r["segment_report_id"]] = r["reported_on"]
    return valid


def evaluate_output(input_csv: Path, output_csv: Path) -> Dict[str, Any]:
    """Evaluate every row of output_csv against input_csv and the SQLite evidence."""
    requests = load_marketing_requests(input_csv)
    req_map = {r.case_id: r for r in requests}

    with output_csv.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        header = reader.fieldnames or []
        rows = list(reader)

    schema_ok = header == OUTPUT_COLUMNS
    row_count_ok = len(rows) == len(requests)
    out_ids = [r["case_id"] for r in rows]
    in_ids = [r.case_id for r in requests]
    ordering_ok = out_ids == in_ids
    unique_ok = len(set(out_ids)) == len(out_ids)

    pool = DatabasePool()
    valid_sources = _load_valid_source_ids(pool)
    for cid in req_map:
        valid_sources[cid] = ""

    verdicts: List[Dict[str, Any]] = []
    passed = 0
    failed = 0

    try:
        for row in rows:
            cid = row["case_id"]
            req = req_map.get(cid)
            issues: List[str] = []

            if req is None:
                issues.append("Unknown case_id not in input requests")
                verdicts.append({"case_id": cid, "verdict": "FAIL", "issues": issues})
                failed += 1
                continue

            # 1. JSON parsing checks
            parsed: Dict[str, Any] = {}
            for col in [
                "allocations_json",
                "decision_metrics_json",
                "creative_recommendations_json",
                "comparisons_json",
                "evidence_refs_json",
            ]:
                try:
                    val = json.loads(row[col])
                    if not isinstance(val, list):
                        issues.append(f"{col} is not a JSON array")
                    parsed[col] = val if isinstance(val, list) else []
                except Exception as exc:
                    issues.append(f"{col} invalid JSON: {exc}")
                    parsed[col] = []

            # 2. Budget reconciliation
            try:
                unalloc = float(row["unallocated_budget_usd"])
            except ValueError:
                issues.append("unallocated_budget_usd is not numeric")
                unalloc = -1.0

            allocs = parsed["allocations_json"]
            total_alloc = sum(float(a.get("allocation_usd", 0)) for a in allocs)
            if unalloc < -1e-6:
                issues.append(f"Negative unallocated_budget_usd: {unalloc}")
            if abs((total_alloc + unalloc) - req.budget_usd) > 1e-4:
                issues.append(
                    f"Budget mismatch: alloc({total_alloc}) + unalloc({unalloc}) != budget({req.budget_usd})"
                )

            # 3. Scope eligibility, caps, and ad_limits
            scopes = {s.scope_id: s for s in get_case_scopes(pool, cid)}
            ad_limits = get_effective_ad_limits(pool, list(scopes.keys()), req.as_of)
            scope_spend: Dict[str, float] = {}
            for a in allocs:
                amt = float(a.get("allocation_usd", 0))
                sid = a.get("scope", {}).get("scope_id", "")
                aid = a.get("ad_variant_id", "")
                if amt < 0:
                    issues.append(f"Negative allocation for {aid} in {sid}")
                sc = scopes.get(sid)
                if sc is None:
                    issues.append(f"Scope {sid} does not belong to {cid}")
                elif sc.eligible != 1:
                    issues.append(f"Allocated to ineligible scope {sid}")
                else:
                    scope_spend[sid] = scope_spend.get(sid, 0.0) + amt
                    if sc.max_spend_usd is not None and scope_spend[sid] > sc.max_spend_usd + 1e-4:
                        issues.append(f"Scope {sid} spend {scope_spend[sid]} exceeds cap {sc.max_spend_usd}")
                lim = ad_limits.get((sid, aid))
                if lim is not None:
                    if lim.remaining_capacity == 0:
                        issues.append(f"Allocated to {aid} in {sid} with remaining_capacity=0")
                    if lim.max_spend_usd is not None and amt > lim.max_spend_usd + 1e-4:
                        issues.append(f"Allocation {amt} for {aid} in {sid} exceeds ad_limit {lim.max_spend_usd}")

            # 4. Decision metrics check for funded placements
            dm_map = {
                (m.get("ad_variant_id"), m.get("scope", {}).get("scope_id")): m
                for m in parsed["decision_metrics_json"]
            }
            for a in allocs:
                key = (a.get("ad_variant_id"), a.get("scope", {}).get("scope_id"))
                dm = dm_map.get(key)
                if dm is None:
                    issues.append(f"Funded {key} missing from decision_metrics_json")
                else:
                    if dm.get("primary", {}).get("status") != "confirmed":
                        issues.append(f"Funded {key} primary metric is not confirmed")
                    if dm.get("secondary", {}).get("meets_limit") is not True:
                        issues.append(f"Funded {key} does not meet secondary limit")

            # 5. Evidence references & no future leakage
            refs = parsed["evidence_refs_json"]
            if not refs:
                issues.append("evidence_refs_json is empty")
            for ref in refs:
                sid = ref.get("source_id", "")
                if sid not in valid_sources:
                    issues.append(f"Fabricated or unknown source_id: {sid}")
                else:
                    dt = valid_sources[sid]
                    if dt and dt > req.as_of:
                        issues.append(f"Future leakage: {sid} dated {dt} > as_of {req.as_of}")

            # 6. Comparisons validation
            for comp in parsed["comparisons_json"]:
                st = comp.get("status")
                comp_id = comp.get("comparison_id")
                if st == "analyzed":
                    if not comp_id or comp_id not in valid_sources:
                        issues.append(f"Invalid analyzed comparison_id: {comp_id}")
                    elif valid_sources[comp_id] > req.as_of:
                        issues.append(f"Future leakage in comparison {comp_id}")
                elif st == "proposed":
                    if comp_id is not None:
                        issues.append("Proposed comparison must have comparison_id=null")
                    if not comp.get("decision_rule"):
                        issues.append("Proposed comparison missing decision_rule")
                if "estimated_cost_usd" in comp and "available_for_test_usd" in comp:
                    expected_fit = comp["available_for_test_usd"] >= comp["estimated_cost_usd"]
                    if comp.get("fits_budget") != expected_fit:
                        issues.append("Inconsistent fits_budget in proposed comparison")

            # 7. Rationale check
            if not row.get("rationale", "").strip():
                issues.append("Empty rationale")

            if issues:
                failed += 1
                verdicts.append({"case_id": cid, "verdict": "FAIL", "issues": issues})
            else:
                passed += 1
                verdicts.append(
                    {
                        "case_id": cid,
                        "verdict": "PASS",
                        "reason": f"Budget (${req.budget_usd}), {len(allocs)} allocation(s), secondary limit ({req.secondary_metric} {req.secondary_operator} {req.secondary_limit_pct}%), and {len(refs)} evidence refs verified as of {req.as_of}.",
                    }
                )
    finally:
        pool.close_all()

    return {
        "schema_ok": schema_ok,
        "row_count_ok": row_count_ok,
        "ordering_ok": ordering_ok,
        "unique_ok": unique_ok,
        "total_cases": len(requests),
        "passed": passed,
        "failed": failed,
        "verdicts": verdicts,
    }


def write_evaluation_reports(report: Dict[str, Any], md_path: Path, json_path: Path) -> None:
    md_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8", newline="\n")

    lines = [
        "# Agent Evaluation Report",
        "",
        f"- **Total Cases Evaluated:** {report['total_cases']}",
        f"- **Passed:** {report['passed']}",
        f"- **Failed:** {report['failed']}",
        f"- **Exact Schema Match:** {report['schema_ok']}",
        f"- **Row Count Match:** {report['row_count_ok']}",
        f"- **Case Ordering Match:** {report['ordering_ok']}",
        f"- **Unique Case IDs:** {report['unique_ok']}",
        "",
        "## Per-Case Verdicts",
        "",
        "| case_id | Verdict | Reason / Issues |",
        "| --- | --- | --- |",
    ]
    for v in report["verdicts"]:
        detail = v.get("reason") or "; ".join(v.get("issues", []))
        lines.append(f"| {v['case_id']} | {v['verdict']} | {detail} |")
    lines.append("")
    md_path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Evaluate agent output.csv.")
    parser.add_argument("--sample", action="store_true", help="Evaluate sample_pred.csv")
    args = parser.parse_args()

    input_csv = SAMPLE_REQUESTS_CSV if args.sample else MARKETING_REQUESTS_CSV
    output_csv = (CACHE_DIR / "sample_pred.csv") if args.sample else OUTPUT_CSV

    report = evaluate_output(input_csv, output_csv)
    write_evaluation_reports(report, EVALUATION_MD, EVALUATION_JSON)
    print(
        f"Evaluated {report['total_cases']} cases: "
        f"{report['passed']} PASS, {report['failed']} FAIL "
        f"(schema_ok={report['schema_ok']}, row_count_ok={report['row_count_ok']})"
    )


if __name__ == "__main__":
    main()
