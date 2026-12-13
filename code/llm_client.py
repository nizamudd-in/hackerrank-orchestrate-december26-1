"""OpenRouter LLM client with retry logic, token accounting, and deterministic fallback."""

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from config import OPENROUTER_API_KEY, OPENROUTER_BASE_URL, OPENROUTER_MODEL


@dataclass
class TokenUsageTracker:
    """Tracks model calls, token counts, and estimated costs across a run."""

    provider: str = "deterministic_fallback"
    model: str = "none"
    calls: int = 0
    fallback_calls: int = 0
    failed_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    estimated_cost_usd: float = 0.0
    per_model: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def record_llm_call(
        self, model: str, input_tok: int, output_tok: int, cost_usd: float = 0.0
    ) -> None:
        self.provider = "openrouter"
        self.model = model
        self.calls += 1
        self.input_tokens += input_tok
        self.output_tokens += output_tok
        self.total_tokens += input_tok + output_tok
        self.estimated_cost_usd += cost_usd
        entry = self.per_model.setdefault(
            model,
            {
                "calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "estimated_cost_usd": 0.0,
            },
        )
        entry["calls"] += 1
        entry["input_tokens"] += input_tok
        entry["output_tokens"] += output_tok
        entry["total_tokens"] += input_tok + output_tok
        entry["estimated_cost_usd"] += cost_usd

    def record_fallback(self) -> None:
        self.fallback_calls += 1

    def record_failure(self) -> None:
        self.failed_calls += 1


class OpenRouterClient:
    """Client for OpenRouter chat completions with structured JSON output and fallback."""

    def __init__(self, tracker: TokenUsageTracker) -> None:
        self.api_key = OPENROUTER_API_KEY
        self.model = OPENROUTER_MODEL
        self.base_url = OPENROUTER_BASE_URL.rstrip("/")
        self.tracker = tracker

    @property
    def is_available(self) -> bool:
        return bool(self.api_key)

    def interpret_case(
        self,
        system_prompt: str,
        evidence_payload: Dict[str, Any],
        max_retries: int = 2,
    ) -> Optional[Dict[str, Any]]:
        """Call OpenRouter to synthesize rationale, creative recs, and comparison text.

        Returns None when API key is absent or calls fail, triggering deterministic fallback.
        """
        if not self.is_available:
            self.tracker.record_fallback()
            return None

        url = f"{self.base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://hackerrank.com/orchestrate",
            "X-Title": "HackerRank Orchestrate Dec 2026 Agent",
        }
        body = {
            "model": self.model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(evidence_payload, ensure_ascii=False)},
            ],
        }
        data = json.dumps(body).encode("utf-8")

        for attempt in range(max_retries + 1):
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = resp.read().decode("utf-8")
                    parsed = json.loads(raw)
                    usage = parsed.get("usage", {})
                    in_tok = int(usage.get("prompt_tokens", 0))
                    out_tok = int(usage.get("completion_tokens", 0))
                    cost = float(usage.get("cost", 0.0) or 0.0)
                    self.tracker.record_llm_call(self.model, in_tok, out_tok, cost)
                    content = parsed["choices"][0]["message"]["content"]
                    return json.loads(content)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, IndexError):
                if attempt < max_retries:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                self.tracker.record_failure()
                self.tracker.record_fallback()
                return None
        return None
