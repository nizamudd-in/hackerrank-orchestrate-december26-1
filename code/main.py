"""Main entry point for the HackerRank Orchestrate December 2026 marketing budget agent."""

import argparse
import csv
import json
import sys
from pathlib import Path
from typing import Dict

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import (
    CACHE_DIR,
    MARKETING_REQUESTS_CSV,
    OUTPUT_COLUMNS,
    OUTPUT_CSV,
    SAMPLE_REQUESTS_CSV,
    USAGE_REPORT_MD,
)
from decision_engine import process_request
from llm_client import OpenRouterClient, TokenUsageTracker
from models import OutputPlan
from tools.brief_retriever import load_marketing_requests
from tools.db import DatabasePool


def _compact_json(obj: object) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def _plan_to_row(plan: OutputPlan) -> Dict[str, str]:
    return {
        "case_id": plan.case_id,
        "allocations_json": _compact_json(plan.allocations),
        "unallocated_budget_usd": str(plan.unallocated_budget_usd),
        "decision_metrics_json": _compact_json(plan.decision_metrics),
        "creative_recommendations_json": _compact_json(plan.creative_recommendations),
        "comparisons_json": _compact_json(plan.comparisons),
        "evidence_refs_json": _compact_json(plan.evidence_refs),
        "rationale": plan.rationale.replace("\r", " ").replace("\n", " ").strip(),
    }


def write_usage_report(tracker: TokenUsageTracker, num_requests: int, out_path: Path) -> None:
    """Write evaluation/usage_report.md for the completed run."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    avg_tokens = (tracker.total_tokens / num_requests) if num_requests > 0 else 0.0
    avg_cost = (tracker.estimated_cost_usd / num_requests) if num_requests > 0 else 0.0

    lines = [
        "# Token Usage and Cost Report",
        "",
        f"- **Requests Processed:** {num_requests}",
        f"- **Primary Execution Mode:** {tracker.provider}",
        f"- **OpenRouter Model Calls:** {tracker.calls}",
        f"- **Deterministic Fallback Calls:** {tracker.fallback_calls}",
        f"- **Failed API Calls:** {tracker.failed_calls}",
        f"- **Total Input Tokens:** {tracker.input_tokens}",
        f"- **Total Output Tokens:** {tracker.output_tokens}",
        f"- **Total Tokens:** {tracker.total_tokens}",
        f"- **Average Tokens per Request:** {avg_tokens:.2f}",
        f"- **Estimated Total Cost (USD):** ${tracker.estimated_cost_usd:.6f}",
        f"- **Estimated Cost per Request (USD):** ${avg_cost:.6f}",
        "",
        "## Per-Model Breakdown",
        "",
    ]
    if tracker.per_model:
        lines.append("| Provider / Model | Calls | Input Tokens | Output Tokens | Total Tokens | Estimated Cost (USD) |")
        lines.append("| --- | ---: | ---: | ---: | ---: | ---: |")
        for m, stats in sorted(tracker.per_model.items()):
            lines.append(
                f"| openrouter/{m} | {stats['calls']} | {stats['input_tokens']} | "
                f"{stats['output_tokens']} | {stats['total_tokens']} | ${stats['estimated_cost_usd']:.6f} |"
            )
    else:
        lines.append(
            "No external LLM API calls were made during this run (`OPENROUTER_API_KEY` was not set); "
            f"all {num_requests} requests were processed via the deterministic statistical and structured-reasoning fallback (0 tokens, $0.000000)."
        )
    lines.append("")
    out_path.write_text("\n".join(lines), encoding="utf-8", newline="\n")


def run_pipeline(
    input_csv: Path,
    output_csv: Path,
    resume: bool = True,
    write_usage: bool = True,
) -> int:
    requests = load_marketing_requests(input_csv)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file = CACHE_DIR / f"{input_csv.stem}_cache.jsonl"

    completed: Dict[str, Dict[str, str]] = {}
    if resume and cache_file.exists():
        for line in cache_file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            completed[row["case_id"]] = row

    pool = DatabasePool()
    tracker = TokenUsageTracker()
    llm_client = OpenRouterClient(tracker)

    try:
        with cache_file.open("a", encoding="utf-8", newline="\n") as cf:
            for req in requests:
                if req.case_id in completed:
                    continue
                plan = process_request(req, pool, llm_client)
                row = _plan_to_row(plan)
                completed[req.case_id] = row
                cf.write(json.dumps(row, ensure_ascii=False) + "\n")
    finally:
        pool.close_all()

    output_csv.parent.mkdir(parents=True, exist_ok=True)
    with output_csv.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=OUTPUT_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for req in requests:
            writer.writerow(completed[req.case_id])

    if write_usage:
        write_usage_report(tracker, len(requests), USAGE_REPORT_MD)

    return len(requests)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run marketing budget allocation agent.")
    parser.add_argument("--sample", action="store_true", help="Run on sample_marketing_requests.csv")
    parser.add_argument("--no-resume", action="store_true", help="Ignore cached intermediate results")
    parser.add_argument("--output", type=Path, default=None, help="Override output CSV path")
    args = parser.parse_args()

    input_csv = SAMPLE_REQUESTS_CSV if args.sample else MARKETING_REQUESTS_CSV
    if args.output:
        output_csv = args.output
    elif args.sample:
        output_csv = CACHE_DIR / "sample_pred.csv"
    else:
        output_csv = OUTPUT_CSV

    count = run_pipeline(
        input_csv=input_csv,
        output_csv=output_csv,
        resume=not args.no_resume,
        write_usage=not args.sample,
    )
    print(f"Processed {count} requests -> {output_csv}")


if __name__ == "__main__":
    main()
