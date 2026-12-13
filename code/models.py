"""Structured data models for requests, evidence, metrics, and output plans."""

from dataclasses import dataclass, field, asdict
from typing import Any, Dict, List, Optional


@dataclass
class MarketingRequest:
    case_id: str
    campaign_id: str
    question: str
    as_of: str
    decision_deadline: str
    budget_usd: float
    objective: str
    success_event: str
    outcome_value_usd: Optional[float]
    incentive_cost_usd: Optional[float]
    secondary_metric: str
    secondary_operator: str
    secondary_limit_pct: float


@dataclass
class CampaignBrief:
    campaign_id: str
    title: str
    raw_text: str
    primary_metric_desc: str
    qualifying_outcome_desc: str
    total_budget_usd: Optional[float]
    testing_allowance_usd: Optional[float]
    decision_deadline_desc: str
    source_file: str


@dataclass
class ScopeRecord:
    scope_id: str
    case_id: Optional[str]
    country: str
    region: Optional[str]
    audience: str
    platform: str
    channel: str
    device: Optional[str]
    os: Optional[str]
    language: Optional[str]
    age_band: Optional[str]
    eligible: Optional[int]
    max_spend_usd: Optional[float]


@dataclass
class AdRecord:
    ad_id: str
    campaign_id: str
    ad_copy: str
    cta: str
    media_path: str
    ad_source: str
    brand: str


@dataclass
class AdLimitRecord:
    limit_id: str
    scope_id: str
    ad_id: str
    max_spend_usd: Optional[float]
    remaining_capacity: Optional[int]
    effective_on: str
    reported_on: str
    reason: str


@dataclass
class DeliveryPerformance:
    delivery_id: str
    scope_id: str
    ad_id: str
    delivery_date: str
    impressions: int
    clicks: int
    interactions: Optional[int]
    video_starts: Optional[int]
    spend_usd: float
    outcome_report_id: Optional[str] = None
    outcome_count: Optional[int] = None
    outcome_status: str = "unavailable"
    outcome_reported_on: Optional[str] = None
    outcome_settles_on: Optional[str] = None
    measurement_definition: Optional[str] = None
    secondary_report_id: Optional[str] = None
    secondary_numerator: Optional[int] = None
    secondary_denominator: Optional[int] = None
    secondary_window_days: Optional[int] = None
    secondary_rate_pct: Optional[float] = None
    secondary_status: str = "unavailable"
    secondary_reported_on: Optional[str] = None
    secondary_settles_on: Optional[str] = None
    meets_secondary_limit: Optional[bool] = None


@dataclass
class EvidenceRef:
    source_id: str
    detail: str

    def to_dict(self) -> Dict[str, Any]:
        return {"source_id": self.source_id, "detail": self.detail}


@dataclass
class OutputPlan:
    case_id: str
    allocations: List[Dict[str, Any]] = field(default_factory=list)
    unallocated_budget_usd: float = 0.0
    decision_metrics: List[Dict[str, Any]] = field(default_factory=list)
    creative_recommendations: List[Dict[str, Any]] = field(default_factory=list)
    comparisons: List[Dict[str, Any]] = field(default_factory=list)
    evidence_refs: List[Dict[str, Any]] = field(default_factory=list)
    rationale: str = ""
