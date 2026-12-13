# Marketing Budget Allocation Agent — HackerRank Orchestrate December 2026

## Setup & Reproduction

Requires Python 3.11+ (uses only the Python standard library; no external dependencies required).

Optional OpenRouter LLM configuration (if omitted, runs deterministically via the statistical & structured-reasoning fallback):

```bash
export OPENROUTER_API_KEY="your-key"
export OPENROUTER_MODEL="openai/gpt-4o-mini"
```

### Reproduce `output.csv` and Evaluation Reports

Run from the repository root:

```bash
python3 code/main.py --no-resume
python3 code/evaluation/main.py
python3 -m unittest discover -s code/tests -v
```

- `output.csv` is written to the repository root.
- `code/evaluation/evaluation.md` and `code/evaluation/evaluation_report.json` contain the per-case evaluation verdicts.
- `code/evaluation/usage_report.md` contains the token usage and cost breakdown for the run.

## Architecture

- `code/tools/brief_retriever.py`: Loads campaign briefs (`dataset/campaign_briefs/*.md`) and marketing requests.
- `code/tools/performance_retriever.py`: Retrieves scopes, effective `ad_limits` (`effective_on <= as_of` and `reported_on <= as_of`), deliveries, `outcome_reports`, and `secondary_reports` strictly up to `as_of`.
- `code/tools/creative_inspector.py`: Extracts ad copy, CTA, media metadata, and `video_segment_metrics` timestamps.
- `code/tools/comparison_retriever.py`: Retrieves completed `ab_tests` as of `as_of` and aggregates arm-level outcomes and secondary rates.
- `code/decision_engine.py`: Enforces eligibility, scope caps, ad limits, shared caps, indivisible block bookings, secondary KPI limits, and objective-specific optimization (`cost_per_outcome`, `max_confirmed_outcomes`, `net_value`).
- `code/llm_client.py`: Optional OpenRouter integration with retry logic, token/cost tracking, and deterministic fallback.
- `code/evaluation/main.py`: Validates schema, 1-to-1 case coverage, budget reconciliation, cap compliance, secondary limits, source ID existence, and no future information leakage.

## Reproducibility & Nondeterminism

When `OPENROUTER_API_KEY` is unset, execution is 100% deterministic. When enabled, `temperature=0.0` is used for OpenRouter calls, and only the qualitative `rationale` text is synthesized by the LLM; all allocations, metrics, and evidence IDs remain deterministically computed and verified.
