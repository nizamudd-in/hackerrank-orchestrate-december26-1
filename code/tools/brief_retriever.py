"""Client brief and marketing request retrieval tools."""

import csv
import re
from pathlib import Path
from typing import Dict, List, Optional

from config import CAMPAIGN_BRIEFS_DIR
from models import CampaignBrief, MarketingRequest


_BRIEF_CACHE: Dict[str, CampaignBrief] = {}


def _load_all_briefs() -> None:
    if _BRIEF_CACHE:
        return
    for md_path in sorted(CAMPAIGN_BRIEFS_DIR.glob("*.md")):
        text = md_path.read_text(encoding="utf-8")
        m_cid = re.search(r"\*\*Campaign ID\*\*\s*`([^`]+)`", text)
        if not m_cid:
            continue
        cid = m_cid.group(1).strip()
        title_line = text.splitlines()[0].lstrip("# ").strip() if text.splitlines() else cid
        m_pm = re.search(r"\*\*Primary metric\*\*\s*(.+)", text)
        m_qo = re.search(r"\*\*Qualifying outcome\*\*\s*(.+)", text)
        m_tb = re.search(r"\*\*Total budget\*\*\s*USD\s*([0-9]+(?:\.[0-9]+)?)", text)
        m_ta = re.search(r"\*\*Testing allowance\*\*\s*Up to USD\s*([0-9]+(?:\.[0-9]+)?)", text)
        m_dd = re.search(r"\*\*Decision deadline\*\*\s*(.+)", text)
        _BRIEF_CACHE[cid] = CampaignBrief(
            campaign_id=cid,
            title=title_line,
            raw_text=text,
            primary_metric_desc=m_pm.group(1).strip() if m_pm else "",
            qualifying_outcome_desc=m_qo.group(1).strip() if m_qo else "",
            total_budget_usd=float(m_tb.group(1)) if m_tb else None,
            testing_allowance_usd=float(m_ta.group(1)) if m_ta else None,
            decision_deadline_desc=m_dd.group(1).strip() if m_dd else "",
            source_file=f"dataset/campaign_briefs/{md_path.name}",
        )


def get_campaign_brief(campaign_id: str) -> Optional[CampaignBrief]:
    """Retrieve structured campaign brief by campaign_id."""
    _load_all_briefs()
    return _BRIEF_CACHE.get(campaign_id)


def load_marketing_requests(csv_path: Path) -> List[MarketingRequest]:
    """Load marketing requests from a CSV file into typed MarketingRequest objects."""
    requests: List[MarketingRequest] = []
    with csv_path.open("r", encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            ov = row.get("outcome_value_usd", "").strip()
            ic = row.get("incentive_cost_usd", "").strip()
            requests.append(
                MarketingRequest(
                    case_id=row["case_id"].strip(),
                    campaign_id=row["campaign_id"].strip(),
                    question=row["question"].strip(),
                    as_of=row["as_of"].strip(),
                    decision_deadline=row["decision_deadline"].strip(),
                    budget_usd=float(row["budget_usd"]),
                    objective=row["objective"].strip(),
                    success_event=row["success_event"].strip(),
                    outcome_value_usd=float(ov) if ov else None,
                    incentive_cost_usd=float(ic) if ic else None,
                    secondary_metric=row["secondary_metric"].strip(),
                    secondary_operator=row["secondary_operator"].strip(),
                    secondary_limit_pct=float(row["secondary_limit_pct"]),
                )
            )
    return requests
