"""Deterministic SQLite evidence retrieval, cutoff filtering, and budget allocation engine.

Reads the 8 HackerRank Orchestrate SQLite databases and campaign briefs strictly
as of each request's `as_of` cutoff date. Produces exact, reproducible decision
metrics, constrained budget allocations, completed A/B test analyses, video
segment analytics, and structured evidence citations with zero cutoff leakage.
"""

from __future__ import annotations

import csv
import json
import math
import os
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _round_clean(val: Optional[float], digits: int = 2) -> Optional[float | int]:
    if val is None or not math.isfinite(val):
        return None
    r = round(float(val), digits)
    if abs(r - round(r)) < 1e-9:
        return int(round(r))
    return r


def _parse_float(raw: Any) -> Optional[float]:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _parse_contribution_from_reason(reason: str) -> Optional[float]:
    """Extract per-order dollar contribution from signed finance terms in ad_limits.reason."""
    if not reason:
        return None
    low = reason.lower()
    if "not approved" in low or "next-cycle" in low:
        return None
    m = re.search(r"contribution\s+(?:is\s+)?\$([0-9]+(?:\.[0-9]+)?)", reason, re.I)
    if m:
        return float(m.group(1))
    return None


def _parse_question_contributions(question: str, as_of: str) -> Dict[str, float]:
    """Extract per-ad signed contribution terms published/effective on or before as_of."""
    if not question or "contribution" not in question.lower():
        return {}
    # Check if a specific effective date is stated right before the amounts
    eff_match = re.search(r"effective\s+on\s+(\d{4}-\d{2}-\d{2})", question, re.I)
    if eff_match and eff_match.group(1) > as_of:
        return {}
    out: Dict[str, float] = {}
    for m in re.finditer(r"\$([0-9]+(?:\.[0-9]+)?)(?:\s+per\s+[\w\s-]+?)?\s+for\s+(ad_\d+)", question, re.I):
        out[m.group(2)] = float(m.group(1))
    return out


def _format_ms_range(start_ms: int, end_ms: int) -> str:
    def fmt(ms: int) -> str:
        secs = ms / 1000.0
        mins = int(secs // 60)
        rem = secs - mins * 60
        if abs(rem - round(rem)) < 0.05:
            return f"{mins:02d}:{int(round(rem)):02d}"
        return f"{mins:02d}:{rem:04.1f}"

    return f"{fmt(start_ms)}–{fmt(end_ms)}"


class DatasetStore:
    """In-memory indexed loader over the 8 SQLite databases and campaign briefs."""

    def __init__(self, dataset_dir: str | Path):
        self.dataset_dir = Path(dataset_dir)
        self.briefs: Dict[str, str] = {}
        self.ads_by_id: Dict[str, Dict[str, Any]] = {}
        self.ads_by_campaign: Dict[str, List[Dict[str, Any]]] = {}
        self.scopes_by_id: Dict[str, Dict[str, Any]] = {}
        self.scopes_by_case: Dict[str, List[Dict[str, Any]]] = {}
        self.deliveries_by_scope: Dict[str, List[Dict[str, Any]]] = {}
        self.deliveries_by_id: Dict[str, Dict[str, Any]] = {}
        self.deliveries_by_ad: Dict[str, List[Dict[str, Any]]] = {}
        self.outcomes_by_delivery: Dict[str, List[Dict[str, Any]]] = {}
        self.secondaries_by_delivery: Dict[str, List[Dict[str, Any]]] = {}
        self.limits_by_scope_ad: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        self.ab_tests_by_delivery: Dict[str, List[Dict[str, Any]]] = {}
        self.ab_tests_by_comp: Dict[str, List[Dict[str, Any]]] = {}
        self.video_segments_by_delivery: Dict[str, List[Dict[str, Any]]] = {}
        self._load_all()

    def _query_all(self, db_file: str, sql: str) -> List[Dict[str, Any]]:
        conn = sqlite3.connect(str(self.dataset_dir / db_file))
        conn.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in conn.execute(sql).fetchall()]
        finally:
            conn.close()

    def _load_all(self) -> None:
        brief_dir = self.dataset_dir / "campaign_briefs"
        if brief_dir.is_dir():
            for p in sorted(brief_dir.iterdir()):
                if p.is_file():
                    text = p.read_text(encoding="utf-8", errors="replace").strip()
                    self.briefs[p.stem] = text
                    m = re.search(r"Campaign ID\*\*\s+`?(campaign_\d+)`?", text, re.I)
                    if m:
                        self.briefs[m.group(1)] = text

        for row in self._query_all("ads.sqlite", "SELECT * FROM ads"):
            self.ads_by_id[row["ad_id"]] = row
            self.ads_by_campaign.setdefault(row["campaign_id"], []).append(row)

        for row in self._query_all("case_scopes.sqlite", "SELECT * FROM case_scopes"):
            self.scopes_by_id[row["scope_id"]] = row
            if row["case_id"]:
                self.scopes_by_case.setdefault(row["case_id"], []).append(row)

        for row in self._query_all("delivery_report.sqlite", "SELECT * FROM delivery_report"):
            self.deliveries_by_id[row["delivery_id"]] = row
            self.deliveries_by_scope.setdefault(row["scope_id"], []).append(row)
            self.deliveries_by_ad.setdefault(row["ad_id"], []).append(row)

        for row in self._query_all("outcome_reports.sqlite", "SELECT * FROM outcome_reports"):
            self.outcomes_by_delivery.setdefault(row["delivery_id"], []).append(row)

        for row in self._query_all("secondary_reports.sqlite", "SELECT * FROM secondary_reports"):
            self.secondaries_by_delivery.setdefault(row["delivery_id"], []).append(row)

        for row in self._query_all("ad_limits.sqlite", "SELECT * FROM ad_limits"):
            self.limits_by_scope_ad.setdefault((row["scope_id"], row["ad_id"]), []).append(row)

        for row in self._query_all("ab_tests.sqlite", "SELECT * FROM ab_tests"):
            self.ab_tests_by_delivery.setdefault(row["delivery_id"], []).append(row)
            self.ab_tests_by_comp.setdefault(row["comparison_id"], []).append(row)

        for row in self._query_all("video_segment_metrics.sqlite", "SELECT * FROM video_segment_metrics"):
            self.video_segments_by_delivery.setdefault(row["delivery_id"], []).append(row)

    def load_requests(self, filename: str) -> List[Dict[str, Any]]:
        with open(self.dataset_dir / filename, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))


def _latest_outcome_report(
    reports: List[Dict[str, Any]],
    success_event: str,
    as_of: str,
) -> Optional[Dict[str, Any]]:
    """Select the latest outcome report for `success_event` with reported_on <= as_of."""
    eligible = [
        r for r in reports
        if r["event"] == success_event and r["reported_on"] <= as_of
    ]
    if not eligible:
        return None
    # Prefer latest reported_on; if tied, prefer settled (count is not None), then latest report_id
    eligible.sort(
        key=lambda r: (
            r["reported_on"],
            1 if r["count"] is not None else 0,
            r["report_id"],
        )
    )
    return eligible[-1]


def _latest_secondary_report(
    reports: List[Dict[str, Any]],
    metric_name: str,
    as_of: str,
) -> Optional[Dict[str, Any]]:
    """Select the latest secondary report for `metric_name` with reported_on <= as_of."""
    eligible = [
        r for r in reports
        if r["metric"] == metric_name and r["reported_on"] <= as_of
    ]
    if not eligible:
        return None
    eligible.sort(
        key=lambda r: (
            r["reported_on"],
            1 if r["numerator"] is not None else 0,
            r["report_id"],
        )
    )
    return eligible[-1]


def _effective_ad_limit(
    limits: List[Dict[str, Any]],
    as_of: str,
) -> Optional[Dict[str, Any]]:
    """Select the latest effective ad limit where reported_on <= as_of and effective_on <= as_of."""
    eligible = [
        r for r in limits
        if r["reported_on"] <= as_of and r["effective_on"] <= as_of
    ]
    if not eligible:
        return None
    eligible.sort(key=lambda r: (r["effective_on"], r["reported_on"], r["limit_id"]))
    return eligible[-1]


def _check_limit(value: Optional[float], operator: str, limit_pct: float) -> Optional[bool]:
    if value is None:
        return None
    # Exact comparison with tiny float tolerance for boundary equality (e.g., 94.0 >= 94.0)
    eps = 1e-9
    if operator == "<=":
        return value <= limit_pct + eps
    if operator == "<":
        return value < limit_pct - eps
    if operator == ">=":
        return value >= limit_pct - eps
    if operator == ">":
        return value > limit_pct + eps
    return None


def evaluate_case(store: DatasetStore, req: Dict[str, Any]) -> Dict[str, Any]:
    """Compute complete cutoff-safe evidence, metrics, allocations, and A/B analyses for one case."""
    case_id = req["case_id"]
    campaign_id = req["campaign_id"]
    as_of = req["as_of"]
    budget_usd = _parse_float(req["budget_usd"]) or 0.0
    objective = req["objective"].strip()
    success_event = req["success_event"].strip()
    outcome_value_usd = _parse_float(req.get("outcome_value_usd"))
    incentive_cost_usd = _parse_float(req.get("incentive_cost_usd")) or 0.0
    sec_metric = req["secondary_metric"].strip()
    sec_op = req["secondary_operator"].strip()
    sec_limit = _parse_float(req["secondary_limit_pct"])
    if sec_limit is None:
        sec_limit = 0.0

    scopes = store.scopes_by_case.get(case_id, [])
    scope_by_id = {s["scope_id"]: s for s in scopes}

    # Collect deliveries per (scope_id, ad_id) filtered strictly by delivery_date <= as_of
    grouped: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    all_case_deliveries: List[Dict[str, Any]] = []
    for s in scopes:
        for d in store.deliveries_by_scope.get(s["scope_id"], []):
            if d["delivery_date"] <= as_of:
                grouped.setdefault((s["scope_id"], d["ad_id"]), []).append(d)
                all_case_deliveries.append(d)

    # Also check peer deliveries for the same campaign (scope.case_id is NULL)
    campaign_ads = store.ads_by_campaign.get(campaign_id, [])
    peer_ads = [a for a in campaign_ads if a["ad_source"] == "peer"]
    peer_evidence: List[Dict[str, Any]] = []
    for pa in peer_ads:
        for d in store.deliveries_by_ad.get(pa["ad_id"], []):
            if d["delivery_date"] > as_of:
                continue
            sc = store.scopes_by_id.get(d["scope_id"])
            if sc and sc.get("case_id") not in (None, case_id):
                continue
            oc = _latest_outcome_report(store.outcomes_by_delivery.get(d["delivery_id"], []), success_event, as_of)
            sr = _latest_secondary_report(store.secondaries_by_delivery.get(d["delivery_id"], []), sec_metric, as_of)
            peer_evidence.append({
                "ad_id": pa["ad_id"],
                "brand": pa["brand"],
                "ad_copy": pa["ad_copy"],
                "cta": pa["cta"],
                "media_path": pa["media_path"],
                "delivery_id": d["delivery_id"],
                "scope": sc,
                "spend_usd": d["spend_usd"],
                "outcome_report": oc,
                "secondary_report": sr,
            })

    # Evaluate every (scope_id, ad_id) pair
    candidates: List[Dict[str, Any]] = []
    decision_metrics: List[Dict[str, Any]] = []
    evidence_refs: List[Dict[str, str]] = [
        {
            "source_id": case_id,
            "detail": (
                f"Budget ${_round_clean(budget_usd)}, objective {objective} on {success_event}, "
                f"secondary limit {sec_metric} {sec_op} {_round_clean(sec_limit)}%, cutoff {as_of}."
            ),
        }
    ]
    seen_ref_ids = {case_id}

    def add_ref(source_id: str, detail: str) -> None:
        if source_id and source_id not in seen_ref_ids:
            seen_ref_ids.add(source_id)
            evidence_refs.append({"source_id": source_id, "detail": detail})

    # Parse any per-ad signed contribution terms from the request question
    question_contribs = _parse_question_contributions(req.get("question", ""), as_of)

    # Track per-delivery computed stats (for A/B tests too)
    delivery_stats: Dict[str, Dict[str, Any]] = {}

    for (scope_id, ad_id), dels in sorted(grouped.items()):
        scope = scope_by_id[scope_id]
        ad = store.ads_by_id.get(ad_id, {})
        ad_source = ad.get("ad_source", "campaign")
        is_eligible_scope = bool(scope["eligible"] == 1)

        eff_limit = _effective_ad_limit(store.limits_by_scope_ad.get((scope_id, ad_id), []), as_of)
        all_limits = store.limits_by_scope_ad.get((scope_id, ad_id), [])
        future_limits = [l for l in all_limits if l["reported_on"] <= as_of and l["effective_on"] > as_of]

        # Determine effective per-outcome value for net_value objective
        eff_outcome_value = outcome_value_usd
        if objective == "net_value" and eff_outcome_value is None:
            if ad_id in question_contribs:
                eff_outcome_value = question_contribs[ad_id]
            elif eff_limit is not None:
                parsed_contrib = _parse_contribution_from_reason(eff_limit.get("reason", ""))
                if parsed_contrib is not None:
                    eff_outcome_value = parsed_contrib

        total_spend = 0.0
        total_outcomes: Optional[int] = 0
        primary_pending = False
        primary_unavailable = False
        primary_settles_on: Optional[str] = None
        outcome_report_ids: List[str] = []

        sec_num: Optional[int] = 0
        sec_den: int = 0
        sec_pending = False
        sec_unavailable = False
        sec_settles_on: Optional[str] = None
        sec_window_days: Optional[int] = None
        sec_report_ids: List[str] = []

        funnel_summary: List[Dict[str, Any]] = []

        for d in sorted(dels, key=lambda x: (x["delivery_date"], x["delivery_id"])):
            did = d["delivery_id"]
            total_spend += float(d["spend_usd"])

            all_oc = store.outcomes_by_delivery.get(did, [])
            oc = _latest_outcome_report(all_oc, success_event, as_of)
            # Capture latest funnel counts for diagnostic context
            for r in all_oc:
                if r["stage"] == "funnel" and r["reported_on"] <= as_of and r["count"] is not None:
                    funnel_summary.append({
                        "delivery_id": did,
                        "report_id": r["report_id"],
                        "event": r["event"],
                        "count": r["count"],
                    })

            if oc is None:
                primary_unavailable = True
            else:
                outcome_report_ids.append(oc["report_id"])
                if oc["count"] is None:
                    primary_pending = True
                    if oc["settles_on"]:
                        primary_settles_on = max(primary_settles_on or "", oc["settles_on"])
                elif total_outcomes is not None:
                    total_outcomes += int(oc["count"])

            sr = _latest_secondary_report(store.secondaries_by_delivery.get(did, []), sec_metric, as_of)
            if sr is None:
                sec_unavailable = True
            else:
                sec_report_ids.append(sr["report_id"])
                sec_window_days = sr["window_days"]
                if sr["numerator"] is None:
                    sec_pending = True
                    if sr["settles_on"]:
                        sec_settles_on = max(sec_settles_on or "", sr["settles_on"])
                else:
                    if sr["denominator"] == 0:
                        sec_unavailable = True
                    else:
                        if sec_num is not None:
                            sec_num += int(sr["numerator"])
                        sec_den += int(sr["denominator"])

            # Save single-delivery stats for A/B comparison analysis
            d_oc_cnt = oc["count"] if (oc and oc["count"] is not None) else None
            d_cpo = (d["spend_usd"] / d_oc_cnt) if (d_oc_cnt and d_oc_cnt > 0) else None
            d_sec_pct = (100.0 * sr["numerator"] / sr["denominator"]) if (sr and sr["numerator"] is not None and sr["denominator"] > 0) else None
            delivery_stats[did] = {
                "delivery_id": did,
                "ad_id": ad_id,
                "scope_id": scope_id,
                "delivery_date": d["delivery_date"],
                "spend_usd": d["spend_usd"],
                "impressions": d["impressions"],
                "clicks": d["clicks"],
                "video_starts": d["video_starts"],
                "qualifying_outcomes": d_oc_cnt,
                "outcome_report_id": oc["report_id"] if oc else None,
                "outcome_settles_on": oc["settles_on"] if oc else None,
                "cost_per_outcome": _round_clean(d_cpo),
                "secondary_pct": _round_clean(d_sec_pct),
                "secondary_num": sr["numerator"] if sr else None,
                "secondary_den": sr["denominator"] if sr else None,
                "secondary_report_id": sr["report_id"] if sr else None,
                "secondary_settles_on": sr["settles_on"] if sr else None,
                "secondary_window_days": sr["window_days"] if sr else None,
                "meets_limit": _check_limit(d_sec_pct, sec_op, sec_limit),
            }

        # Compute primary metric value & status
        if primary_pending:
            p_status = "pending"
            p_val: Optional[float] = None
            p_unit = "USD" if objective in ("cost_per_outcome", "net_value") else "count"
            q_out = None
        elif primary_unavailable:
            p_status = "unavailable"
            p_val = None
            p_unit = "USD" if objective in ("cost_per_outcome", "net_value") else "count"
            q_out = None
        else:
            q_out = total_outcomes or 0
            if objective == "cost_per_outcome":
                p_unit = "USD"
                if q_out > 0:
                    p_status = "confirmed"
                    p_val = total_spend / q_out
                else:
                    p_status = "unavailable"
                    p_val = None
            elif objective == "net_value":
                p_unit = "USD"
                if eff_outcome_value is not None:
                    p_status = "confirmed"
                    p_val = q_out * (eff_outcome_value - incentive_cost_usd) - total_spend
                else:
                    p_status = "unavailable"
                    p_val = None
            elif objective == "max_confirmed_outcomes":
                p_unit = "count"
                p_status = "confirmed"
                p_val = float(q_out)
            else:
                p_unit = "USD"
                p_status = "confirmed" if q_out > 0 else "unavailable"
                p_val = (total_spend / q_out) if q_out > 0 else None

        # Compute secondary metric value & status
        if sec_pending:
            s_status = "pending"
            s_val: Optional[float] = None
            s_meets: Optional[bool] = None
        elif sec_unavailable or sec_den <= 0 or sec_num is None:
            s_status = "unavailable"
            s_val = None
            s_meets = None
        else:
            s_status = "confirmed"
            s_val = 100.0 * sec_num / sec_den
            s_meets = _check_limit(s_val, sec_op, sec_limit)

        # Compute marginal efficiency (higher = better priority for budget allocation)
        efficiency: Optional[float] = None
        can_fund = (
            is_eligible_scope
            and ad_source == "campaign"
            and p_status == "confirmed"
            and p_val is not None
            and s_status == "confirmed"
            and s_meets is True
        )

        # Check spend caps
        scope_cap = scope["max_spend_usd"] if scope["max_spend_usd"] is not None else budget_usd
        ad_cap = budget_usd
        if eff_limit is not None:
            if eff_limit["max_spend_usd"] is not None:
                ad_cap = min(ad_cap, float(eff_limit["max_spend_usd"]))
            if eff_limit["remaining_capacity"] is not None and int(eff_limit["remaining_capacity"]) <= 0:
                ad_cap = 0.0

        if can_fund:
            if objective == "cost_per_outcome":
                if p_val > 0:
                    efficiency = 1.0 / p_val  # lower cost_per_outcome = higher efficiency
                else:
                    can_fund = False
            elif objective == "net_value":
                if p_val > 0 and total_spend > 0:
                    efficiency = p_val / total_spend  # net contribution per dollar of ad spend
                else:
                    can_fund = False
            elif objective == "max_confirmed_outcomes":
                if q_out and q_out > 0 and total_spend > 0:
                    efficiency = q_out / total_spend  # confirmed outcomes per dollar of ad spend
                else:
                    can_fund = False

        if ad_cap <= 0 or scope_cap <= 0:
            can_fund = False

        dm_entry: Dict[str, Any] = {
            "ad_variant_id": ad_id,
            "scope": {"scope_id": scope_id},
            "spend_usd": _round_clean(total_spend),
            "qualifying_outcomes": q_out,
            "primary": {
                "name": objective,
                "unit": p_unit,
                "value": _round_clean(p_val),
                "status": p_status,
            },
            "secondary": {
                "name": sec_metric,
                "unit": "percent",
                "value": _round_clean(s_val),
                "status": s_status,
                "operator": sec_op,
                "limit": _round_clean(sec_limit),
                "meets_limit": s_meets,
            },
        }
        if s_status == "confirmed" and sec_num is not None:
            dm_entry["secondary"]["numerator"] = sec_num
            dm_entry["secondary"]["denominator"] = sec_den

        # Include eligible-scope campaign ads in decision_metrics (matching worked samples)
        if is_eligible_scope and ad_source == "campaign":
            decision_metrics.append(dm_entry)

        candidates.append({
            "ad_id": ad_id,
            "scope_id": scope_id,
            "scope": scope,
            "ad": ad,
            "eligible": is_eligible_scope,
            "ad_source": ad_source,
            "deliveries": dels,
            "spend_usd": total_spend,
            "qualifying_outcomes": q_out,
            "primary_value": p_val,
            "primary_status": p_status,
            "primary_settles_on": primary_settles_on,
            "secondary_value": s_val,
            "secondary_status": s_status,
            "secondary_settles_on": sec_settles_on,
            "secondary_num": sec_num if s_status == "confirmed" else None,
            "secondary_den": sec_den if s_status == "confirmed" else None,
            "secondary_window_days": sec_window_days,
            "meets_limit": s_meets,
            "efficiency": efficiency,
            "can_fund": can_fund,
            "scope_cap": float(scope_cap),
            "ad_cap": float(ad_cap),
            "effective_limit": eff_limit,
            "future_limits": future_limits,
            "effective_outcome_value": eff_outcome_value,
            "outcome_report_ids": outcome_report_ids,
            "secondary_report_ids": sec_report_ids,
            "funnel_summary": funnel_summary,
            "dm_entry": dm_entry,
        })

    allocations, unallocated = allocate_budget(candidates, scopes, budget_usd)

    # Add grounded evidence_refs for eligible scopes, funded/reviewed reports, and effective ad limits
    for s in scopes:
        if s["eligible"] == 1:
            cap_txt = f"spend cap ${_round_clean(s['max_spend_usd'])}" if s["max_spend_usd"] is not None else "no scope cap"
            add_ref(
                s["scope_id"],
                f"Eligible {s.get('region') or s.get('country')} {s['platform']} {s['channel']} ({s['audience']}); {cap_txt}.",
            )
    for c in candidates:
        if not c["eligible"]:
            continue
        for rid in c["outcome_report_ids"]:
            if c["primary_status"] == "confirmed":
                add_ref(
                    rid,
                    f"{c['ad_id']} in {c['scope_id']}: {c['qualifying_outcomes']} {success_event} on ${_round_clean(c['spend_usd'])} spend ({c['dm_entry']['primary']['name']}={c['dm_entry']['primary']['value']}).",
                )
            elif c["primary_status"] == "pending":
                add_ref(
                    rid,
                    f"{c['ad_id']} in {c['scope_id']}: outcome pending (settles {c['primary_settles_on']}).",
                )
        for rid in c["secondary_report_ids"]:
            if c["secondary_status"] == "confirmed":
                add_ref(
                    rid,
                    f"{c['ad_id']} in {c['scope_id']}: {sec_metric} {c['dm_entry']['secondary']['value']}% ({c['secondary_num']}/{c['secondary_den']}), {'meets' if c['meets_limit'] else 'misses'} {sec_op} {_round_clean(sec_limit)}%.",
                )
            elif c["secondary_status"] == "pending":
                add_ref(
                    rid,
                    f"{c['ad_id']} in {c['scope_id']}: {sec_metric} pending (settles {c['secondary_settles_on']}).",
                )
        if c["effective_limit"] is not None:
            el = c["effective_limit"]
            add_ref(
                el["limit_id"],
                f"{c['ad_id']} in {c['scope_id']}: effective {el['effective_on']}, max spend ${_round_clean(el['max_spend_usd'])}. {el['reason']}",
            )

    # Extract completed A/B comparisons relevant to this case's deliveries (reported_on <= as_of)
    relevant_comp_ids = sorted({
        ab["comparison_id"]
        for d in all_case_deliveries
        for ab in store.ab_tests_by_delivery.get(d["delivery_id"], [])
        if ab["reported_on"] <= as_of
    })
    analyzed_comparisons: List[Dict[str, Any]] = []
    for comp_id in relevant_comp_ids:
        rows = [r for r in store.ab_tests_by_comp.get(comp_id, []) if r["reported_on"] <= as_of]
        if not rows:
            continue
        arms_map: Dict[str, List[Dict[str, Any]]] = {}
        for r in rows:
            arms_map.setdefault(r["arm_id"], []).append(r)

        arm_ids = sorted(arms_map.keys())
        arm_summaries = []
        for arm_id in arm_ids:
            arm_rows = arms_map[arm_id]
            dids = [r["delivery_id"] for r in arm_rows]
            spend = sum(float(store.deliveries_by_id[did]["spend_usd"]) for did in dids if did in store.deliveries_by_id)
            ads_in_arm = sorted({store.deliveries_by_id[did]["ad_id"] for did in dids if did in store.deliveries_by_id})
            outcomes_list = [delivery_stats[did]["qualifying_outcomes"] for did in dids if did in delivery_stats]
            sec_nums = [delivery_stats[did]["secondary_num"] for did in dids if did in delivery_stats]
            sec_dens = [delivery_stats[did]["secondary_den"] for did in dids if did in delivery_stats]

            if outcomes_list and all(x is not None for x in outcomes_list):
                tot_out = sum(int(x) for x in outcomes_list)
                cpo = _round_clean(spend / tot_out) if tot_out > 0 else None
            else:
                tot_out = None
                cpo = None

            if sec_nums and all(x is not None for x in sec_nums) and sum(int(d or 0) for d in sec_dens) > 0:
                tot_sn = sum(int(x) for x in sec_nums)
                tot_sd = sum(int(d or 0) for d in sec_dens)
                sec_pct = _round_clean(100.0 * tot_sn / tot_sd)
                meets = _check_limit(sec_pct, sec_op, sec_limit)
            else:
                tot_sn = None
                tot_sd = None
                sec_pct = None
                meets = None

            arm_summaries.append({
                "arm_id": arm_id,
                "delivery_ids": dids,
                "ad_ids": ads_in_arm,
                "spend_usd": _round_clean(spend),
                "qualifying_outcomes": tot_out,
                "cost_per_outcome": cpo,
                "secondary_pct": sec_pct,
                "secondary_num": tot_sn,
                "secondary_den": tot_sd,
                "meets_limit": meets,
            })

        changed_text = rows[0]["changed_element"]
        held_text = rows[0]["held_fixed"]
        finding_parts = []
        for a in arm_summaries:
            ad_lbl = "/".join(a["ad_ids"])
            del_lbl = f" ({', '.join(a['delivery_ids'])})" if len(a["delivery_ids"]) > 1 else ""
            p_txt = (
                f"${a['cost_per_outcome']}/outcome (${a['spend_usd']} spend, {a['qualifying_outcomes']} outcomes)"
                if a["cost_per_outcome"] is not None
                else f"outcomes pending (${a['spend_usd']} spend)"
            )
            if a["secondary_pct"] is not None:
                s_txt = f"{a['secondary_pct']}% {sec_metric} ({a['secondary_num']}/{a['secondary_den']}, {'passes' if a['meets_limit'] else 'fails'} {sec_op} {_round_clean(sec_limit)}%)"
            else:
                s_txt = f"{sec_metric} pending"
            finding_parts.append(f"{a['arm_id']} [{ad_lbl}{del_lbl}]: {p_txt}, {s_txt}")

        analyzed_comparisons.append({
            "status": "analyzed",
            "comparison_id": comp_id,
            "arms": arm_ids,
            "varied": [changed_text],
            "held_fixed": [held_text],
            "finding": "; ".join(finding_parts) + ".",
            "_arm_details": arm_summaries,
        })
        add_ref(comp_id, f"Completed A/B comparison across {', '.join(arm_ids)} (reported {rows[0]['reported_on']}).")

    # Extract video segment metrics (reported_on <= as_of) for deliveries in this case
    video_segments: List[Dict[str, Any]] = []
    for d in all_case_deliveries:
        segs = [
            s for s in store.video_segments_by_delivery.get(d["delivery_id"], [])
            if s["reported_on"] <= as_of
        ]
        if segs:
            segs.sort(key=lambda x: x["segment_start_ms"])
            video_segments.append({
                "delivery_id": d["delivery_id"],
                "ad_id": d["ad_id"],
                "scope_id": d["scope_id"],
                "segments": [
                    {
                        "segment_report_id": s["segment_report_id"],
                        "window": _format_ms_range(s["segment_start_ms"], s["segment_end_ms"]),
                        "segment_start_ms": s["segment_start_ms"],
                        "segment_end_ms": s["segment_end_ms"],
                        "playbacks_at_start": s["playbacks_at_start"],
                        "playbacks_at_end": s["playbacks_at_end"],
                        "cta_clicks": s["cta_clicks"],
                    }
                    for s in segs
                ],
            })

    return {
        "case_id": case_id,
        "campaign_id": campaign_id,
        "as_of": as_of,
        "decision_deadline": req.get("decision_deadline", ""),
        "budget_usd": budget_usd,
        "objective": objective,
        "success_event": success_event,
        "outcome_value_usd": outcome_value_usd,
        "incentive_cost_usd": incentive_cost_usd,
        "secondary_metric": sec_metric,
        "secondary_operator": sec_op,
        "secondary_limit_pct": sec_limit,
        "question": req["question"],
        "brief": store.briefs.get(campaign_id, ""),
        "scopes": scopes,
        "candidates": candidates,
        "allocations_json": allocations,
        "unallocated_budget_usd": unallocated,
        "decision_metrics_json": decision_metrics,
        "analyzed_comparisons": analyzed_comparisons,
        "video_segments": video_segments,
        "peer_evidence": peer_evidence,
        "evidence_refs_json": evidence_refs,
    }


def allocate_budget(
    candidates: List[Dict[str, Any]],
    scopes: List[Dict[str, Any]],
    budget_usd: float,
    allowed_ad_ids: Optional[set[str]] = None,
) -> tuple[List[Dict[str, Any]], Any]:
    """Greedy optimal budget allocation across eligible compliant candidates ordered by marginal return per dollar."""
    fundable = [
        c
        for c in candidates
        if c["can_fund"]
        and c["efficiency"] is not None
        and (allowed_ad_ids is None or c["ad_id"] in allowed_ad_ids)
    ]
    fundable.sort(
        key=lambda c: (
            -(c["efficiency"] or 0.0),
            -(c["qualifying_outcomes"] or 0),
            c["ad_id"],
            c["scope_id"],
        )
    )

    remaining_budget = budget_usd
    remaining_scope_cap: Dict[str, float] = {
        s["scope_id"]: float(s["max_spend_usd"] if s["max_spend_usd"] is not None else budget_usd)
        for s in scopes
        if s["eligible"] == 1
    }

    allocations: List[Dict[str, Any]] = []
    for c in fundable:
        if remaining_budget <= 1e-9:
            break
        sid = c["scope_id"]
        avail_scope = remaining_scope_cap.get(sid, 0.0)
        if avail_scope <= 1e-9:
            continue
        amt = min(remaining_budget, avail_scope, c["ad_cap"])
        if amt <= 1e-9:
            continue
        amt_clean = _round_clean(amt)
        allocations.append({
            "ad_variant_id": c["ad_id"],
            "scope": {"scope_id": sid},
            "allocation_usd": amt_clean,
        })
        remaining_budget -= float(amt_clean)
        remaining_scope_cap[sid] = max(0.0, avail_scope - float(amt_clean))

    unallocated = _round_clean(max(0.0, budget_usd - sum(float(a["allocation_usd"]) for a in allocations)))
    return allocations, unallocated

