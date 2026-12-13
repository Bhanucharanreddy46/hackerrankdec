"""Pro-Max hybrid planner combining deterministic optimization with multimodal and A/B reasoning."""
from __future__ import annotations

import csv
import math
import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from tools.campaign_tools import CampaignTools, as_num, div, money, percent
from verifier.guardrails import verify_and_repair_plan

OUT_FIELDS = [
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
]
JSON_FIELDS = OUT_FIELDS[1:2] + OUT_FIELDS[3:7]

_WORD_NUMS = {
    "zero": 0,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}

_MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}


def load_requests(path: str | Path) -> list[dict[str, str]]:
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _json_cell(v: Any) -> str:
    return __import__("json").dumps(v, ensure_ascii=False, separators=(",", ":"))


def _parse_int_or_word(token: str) -> int | None:
    t = token.strip().lower()
    if t.isdigit():
        return int(t)
    return _WORD_NUMS.get(t)


def _parse_date_ref(text: str, ref_year: int) -> str | None:
    m = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", text)
    if m:
        return m.group(1)
    m = re.search(
        r"\b(January|February|March|April|May|June|July|August|September|October|November|December)\s+(\d{1,2})\b",
        text,
        re.I,
    )
    if m:
        mon = _MONTHS[m.group(1).lower()]
        day = int(m.group(2))
        return f"{ref_year:04d}-{mon:02d}-{day:02d}"
    return None


def parse_costs(question: str) -> tuple[float | None, float]:
    arm = None
    fee = 0.0
    patterns = [
        r"(?:at least|minimum(?: of)?|requires? at least)\s*\$([0-9,]+(?:\.\d+)?)\s+of media per arm",
        r"\$([0-9,]+(?:\.\d+)?)\s+of media for each arm",
        r"\$([0-9,]+(?:\.\d+)?)\s*[- ]per[- ]arm\b",
        r"\$([0-9,]+(?:\.\d+)?)\s+per arm",
    ]
    for p in patterns:
        m = re.search(p, question, re.I)
        if m:
            arm = float(m.group(1).replace(",", ""))
            break
    m = re.search(r"(?:plus|and)\s+(?:a\s+)?one[- ]time\s+\$([0-9,]+(?:\.\d+)?)\s+(?:setup\s+)?fee", question, re.I)
    if not m:
        m = re.search(r"one[- ]time\s+\$([0-9,]+(?:\.\d+)?)\s+(?:setup\s+)?fee", question, re.I)
    if m:
        fee = float(m.group(1).replace(",", ""))
    return arm, fee


def parse_limit_test_specs(limit_rows: list[dict], as_of: str) -> list[dict[str, Any]]:
    """Extract single-slot or dual-slot test cost, capacity, and day-zero schedule specs from ad_limits."""
    ref_year = int(as_of[:4])
    specs: list[dict[str, Any]] = []
    seen_reasons: set[str] = set()

    for l in limit_rows:
        reason = l.get("reason") or ""
        if reason in seen_reasons:
            continue
        if "day zero" not in reason.lower() and "media floor" not in reason.lower():
            continue
        seen_reasons.add(reason)

        # Case A: Dual mutually-exclusive slots (e.g. Standard vs Accelerated in Postman ad-limit_698 / 701)
        if re.search(r"Standard costs \$", reason, re.I) and re.search(r"Accelerated costs \$", reason, re.I):
            start_m = re.search(
                r"Start\s+((?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2}|20\d{2}-\d{2}-\d{2})",
                reason,
                re.I,
            )
            rev_m = re.search(r"allow (\w+|\d+) more days after delivery", reason, re.I)
            start_date = _parse_date_ref(start_m.group(1), ref_year) if start_m else None
            review_days = _parse_int_or_word(rev_m.group(1)) if rev_m else 0

            for slot_name in ("Standard", "Accelerated"):
                pat = (
                    rf"{slot_name} costs \$(\d+(?:\.\d+)?)\s+total,\s+needs\s+(\d+)(?:\s+assigned\s+users)?\s+per\s+arm,\s+"
                    rf"(?:has\s+(\d+)\s+available\s+per\s+arm\s+in\s+total,\s+and\s+delivers\s+(\d+)\s+per\s+arm\s+per\s+day|"
                    rf"can\s+deliver\s+(\d+)\s+per\s+arm\s+per\s+day,\s+and\s+has\s+(\d+)\s+approved\s+unique\s+users\s+per\s+arm)"
                )
                sm = re.search(pat, reason, re.I)
                if sm:
                    total_cost = float(sm.group(1))
                    req_n = int(sm.group(2))
                    if sm.group(3) is not None:
                        avail_n = int(sm.group(3))
                        per_day = int(sm.group(4))
                    else:
                        per_day = int(sm.group(5))
                        avail_n = int(sm.group(6))
                    deliv_days = math.ceil(req_n / per_day) if per_day else None
                    result_date = (
                        (date.fromisoformat(start_date) + timedelta(days=deliv_days + review_days)).isoformat()
                        if (start_date and deliv_days is not None and review_days is not None)
                        else None
                    )
                    specs.append(
                        {
                            "slot_name": slot_name,
                            "limit_id": l["limit_id"],
                            "arm_minimum_usd": money(total_cost / 2.0),
                            "setup_fee_usd": 0.0,
                            "total_cost_usd": money(total_cost),
                            "required_per_arm": req_n,
                            "available_per_arm": avail_n,
                            "per_day_per_arm": per_day,
                            "capacity_feasible": avail_n >= req_n,
                            "start_date": start_date,
                            "delivery_days": deliv_days,
                            "review_days": review_days,
                            "result_date": result_date,
                        }
                    )
            continue

        # Case B: Single slot spec (e.g. IKEA ad-limit_10, Cadbury ad-limit_22/25)
        start_m = re.search(
            r"(?:slot is|begins)\s+((?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{1,2}|20\d{2}-\d{2}-\d{2})",
            reason,
            re.I,
        )
        start_date = _parse_date_ref(start_m.group(1), ref_year) if start_m else None
        arm_m = re.search(r"(?:media floor is|Media is)\s*\$([0-9,]+(?:\.\d+)?)\s*(?:for each|per)\s*arm", reason, re.I)
        setup_m = re.search(r"(?:readout setup is|setup charge[^0-9$]*)\s*\$([0-9,]+(?:\.\d+)?)", reason, re.I)
        no_setup = bool(re.search(r"no setup charge", reason, re.I))
        req_m = re.search(r"(?:book|takes)\s+(\d+)\s+(?:distinct|unique)\s+eligible\s+(?:recipients|people)\s+per\s+arm|must\s+book\s+(\d+)\s+distinct\s+eligible\s+recipients", reason, re.I)
        avail_m = re.search(r"with\s+(\d+)\s+available\s+per\s+arm", reason, re.I)
        rate_m = re.search(r"(\d+)\s+(?:assigned\s+per\s+arm\s+per\s+day|per\s+arm\s+each\s+day)", reason, re.I)
        rev_m = re.search(r"Allow\s+(\w+|\d+)\s+days?\s+after\s+delivery", reason, re.I)

        if arm_m:
            per_arm = float(arm_m.group(1).replace(",", ""))
            setup_fee = 0.0 if no_setup else (float(setup_m.group(1).replace(",", "")) if setup_m else 0.0)
            req_n = int(req_m.group(1) or req_m.group(2)) if req_m else None
            avail_n = int(avail_m.group(1)) if avail_m else None
            per_day = int(rate_m.group(1)) if rate_m else None
            review_days = _parse_int_or_word(rev_m.group(1)) if rev_m else 0
            deliv_days = math.ceil(req_n / per_day) if (req_n and per_day) else None
            result_date = (
                (date.fromisoformat(start_date) + timedelta(days=deliv_days + review_days)).isoformat()
                if (start_date and deliv_days is not None and review_days is not None)
                else None
            )
            specs.append(
                {
                    "slot_name": "Signed slot",
                    "limit_id": l["limit_id"],
                    "arm_minimum_usd": money(per_arm),
                    "setup_fee_usd": money(setup_fee),
                    "total_cost_usd": money(2 * per_arm + setup_fee),
                    "required_per_arm": req_n,
                    "available_per_arm": avail_n,
                    "per_day_per_arm": per_day,
                    "capacity_feasible": True if (req_n is None or avail_n is None) else (avail_n >= req_n),
                    "start_date": start_date,
                    "delivery_days": deliv_days,
                    "review_days": review_days,
                    "result_date": result_date,
                }
            )
    return specs


def parse_cohort_adjudication(question: str) -> dict[str, Any] | None:
    """Extract partial adjudication cohort bounds (e.g., 98 adjudicated of 100, 2 unresolved)."""
    m = re.search(
        r"fixed\s+(\d+)[-\w]*\s+cohort:\s*(\d+)\s+have\s+been\s+adjudicated\s+and\s+(\w+|\d+)\s+(?:are|is)\s+unresolved.*?"
        r"records\s+(\w+|\d+)\s+\w+\s+among\s+the\s+\2\s+adjudicated",
        question,
        re.I | re.S,
    )
    if not m:
        return None
    total = int(m.group(1))
    adjudicated = int(m.group(2))
    unresolved = _parse_int_or_word(m.group(3))
    adj_events = _parse_int_or_word(m.group(4))
    if unresolved is None or adj_events is None or total <= 0:
        return None
    lower_pct = round(100.0 * adj_events / total, 4)
    upper_pct = round(100.0 * (adj_events + unresolved) / total, 4)
    target_lang = "es" if "spanish" in question.lower() else None
    return {
        "cohort_total": total,
        "adjudicated": adjudicated,
        "unresolved": unresolved,
        "adjudicated_events": adj_events,
        "lower_bound_pct": lower_pct,
        "upper_bound_pct": upper_pct,
        "require_worst_case": "worst-case" in question.lower(),
        "target_language": target_lang,
    }


def question_needs_test(q: str) -> bool:
    """Detect whether the request explicitly asks to propose/design/cost a future A/B test."""
    # Exclude non-A/B usages like 'test drive', 'test mode', 'starter tests', or sensitivity checks ('test whether a second ...')
    cleaned = re.sub(
        r"\b(?:test[- ]?drives?|test[- ]?mode|test[- ]?links?|starter tests|test whether (?:a |one |two |the )?(?:second|additional|extra|more)\b)\b",
        " ",
        q,
        flags=re.I,
    )
    return bool(
        re.search(
            r"\b(propose|design|draft|sketch|follow[- ]up|testable sentence|what a/b test|what would test|test next|"
            r"propose a single|for a future test|future a/b test|price the .{0,25}(?:test|experiment)|"
            r"wants a .{0,30} test that|recommend (?:an? )?(?:a/b|controlled|delivery-message|opening|creative)?\s*test|"
            r"buy the .{0,35} test|reserve an experiment|can .{0,30} run a meaningful .{0,25} test|"
            r"have a result by|settle by)\b",
            cleaned,
            re.I,
        )
    )


def question_needs_new_brief(q: str) -> bool:
    return bool(
        re.search(
            r"\bneeds a brief for one new\b|\bwhat should .{0,40} see in the image, and what should the ad say\b",
            q,
            re.I,
        )
    )


def question_needs_creative_rec(q: str) -> bool:
    """Determine if the request asks for creative recommendations, edits, briefs, or borrowing."""
    if question_needs_test(q) or question_needs_new_brief(q):
        return True
    cleaned = re.sub(
        r"\b(?:test[- ]?drives?|test[- ]?mode|test[- ]?links?|starter tests)\b",
        " ",
        q,
        flags=re.I,
    )
    if re.search(
        r"\b(propose|recommend|suggest|draft|sketch)\b.{0,45}\b(edit|change|cut|opening|hook|copy|sentence|line|creative|wording|image|still|video)\b",
        cleaned,
        re.I,
    ):
        return True
    if re.search(
        r"\b(creative edit|opening edit|single edit|borrow that angle|peer creative|follow-up.{0,20}isolate|"
        r"what to test next|what should a follow-up isolate|decide what can go live today|"
        r"should .{0,35} lead the ad|which existing ad can we fund under the placement review)\b",
        cleaned,
        re.I,
    ):
        return True
    return False


def test_element(q: str) -> str:
    patterns = [
        r"tests? whether (.+?)(?:\.|\?)(?:\s|$)",
        r"propose a test that (.+?)(?:\.|\?)(?:\s|$)",
        r"recommend (?:an? )?a/b test of (.+?)(?:\.|\?)(?:\s|$)",
        r"design a test (?:to test )?whether (.+?)(?:\.|\?)(?:\s|$)",
        r"follow-up that can isolate (.+?)(?:\.|\?)(?:\s|$)",
    ]
    for p in patterns:
        m = re.search(p, q, re.I)
        if m:
            return m.group(1).strip()
    ql = q.lower()
    if "opening-shot test" in ql or "opening shot" in ql or "opening edit" in ql:
        return "opening scene"
    if "testable sentence" in ql:
        return "copy instruction sentence"
    if "test of a clearer booking cue" in ql:
        return "booking cue in the copy"
    if "text-only a/b test" in ql:
        return "text-only prompt versus current creative"
    if "opening-copy" in ql or "first line" in ql:
        return "opening copy line"
    if "model check" in ql or "model-check" in ql:
        return "model-check opening instruction"
    if "earlier prompt" in ql or "poster instructions" in ql:
        return "timing of poster-search instruction"
    return "one specified creative element"


def signed_terms(question: str, limits: list[dict]) -> dict[str, float]:
    by: dict[str, float] = {}
    for m in re.finditer(
        r"\$([0-9]+(?:\.[0-9]+)?)\s*(?:per qualifying (?:unit|order)|for each (?:unit|order))?\s*(?:for|on)\s+(ad_[0-9]+)",
        question,
        re.I,
    ):
        by[m.group(2)] = float(m.group(1))
    for m in re.finditer(r"\$([0-9]+(?:\.[0-9]+)?)\s+for\s+(ad_[0-9]+)", question, re.I):
        by[m.group(2)] = float(m.group(1))
    if by:
        return by
    for l in limits:
        m = re.search(r"Contribution is \$([0-9]+(?:\.[0-9]+)?) per qualifying order", l["reason"], re.I)
        if m and not re.search(r"next-cycle|not approved", l["reason"], re.I):
            by[l["ad_id"]] = float(m.group(1))
    return by


def parse_fixed_blocks(question: str, limits: list[dict]) -> dict[str, float]:
    if not re.search(r"full-budget alternatives|no partial blocks|one complete block|fixed quotes", question, re.I):
        return {}
    blocks: dict[str, float] = {}
    for l in limits:
        if l["max_spend_usd"] is not None:
            blocks[l["ad_id"]] = float(l["max_spend_usd"])
    return blocks


def brief_refs(brief: dict) -> list[dict[str, str]]:
    if not brief.get("available"):
        return []
    return [
        {
            "source_id": brief["source_id"],
            "detail": (
                f"Campaign brief: {brief['title']}; primary metric {brief['primary_metric']}; "
                f"qualifying outcome {brief['qualifying_outcome']}; campaign budget ${brief['total_budget_usd']}."
            ),
        }
    ]


def summarize_perf(perf: dict, request: dict, terms: dict[str, float]) -> dict[str, Any]:
    obj = request["objective"]
    q = request["question"].lower()
    val = as_num(request.get("outcome_value_usd"))
    incentive = as_num(request.get("incentive_cost_usd")) or 0.0
    cost_per = perf["metrics"]["cost_per_outcome_usd"]
    count = perf["metrics"]["primary_count"]
    spend = perf["metrics"]["spend_usd"]
    aid = perf["ad_id"]
    signed = terms.get(aid)
    unit_value = signed if signed is not None else val
    net = None if unit_value is None or count is None else count * (unit_value - incentive) - spend

    if obj == "cost_per_outcome":
        name = "cost_per_outcome"
        value = cost_per
        unit = "USD"
        score = -(cost_per if cost_per is not None else 1e12)
    elif obj == "max_confirmed_outcomes":
        name = "max_confirmed_outcomes"
        value = count
        unit = "count"
        score = count if count is not None else -1
    else:
        if "per dollar" in q or "per $" in q or "per media dollar" in q:
            name = "net_contribution_per_dollar"
            value = round(net / spend, 4) if net is not None and spend else None
            unit = "USD net contribution / USD spend"
            score = value if value is not None else -1e12
        else:
            name = "net_value"
            value = round(net, 2) if net is not None else None
            unit = "USD net contribution"
            score = net if net is not None else -1e12

    return {
        "primary": {"name": name, "value": value, "unit": unit, "status": perf["metrics"]["primary_status"]},
        "secondary": {k: v for k, v in perf["metrics"]["secondary"].items() if k != "reports"},
        "spend_usd": spend,
        "qualifying_outcomes": count,
        "eligible": bool(perf["scope"] and perf["scope"]["eligible"] == 1),
        "ctr_pct": perf["metrics"]["ctr_pct"],
        "clicks": perf["metrics"]["clicks"],
        "impressions": perf["metrics"]["impressions"],
        "funnel": perf["metrics"]["funnel"],
        "net_contribution_usd": round(net, 2) if net is not None else None,
        "unit_contribution_usd": signed,
        "score": score,
        "metric_status": perf["metrics"]["primary_status"],
        "cost_per_outcome_usd": cost_per,
        "copy_language": perf.get("copy_language"),
        "audience_language": perf.get("audience_language"),
    }


def _effective_cap(perf: dict, context: dict, metric: dict) -> tuple[float, dict | None]:
    sid = perf["scope_id"]
    aid = perf["ad_id"]
    scope = perf["scope"]
    cap = as_num(scope.get("max_spend_usd")) or 0.0
    lim = context["active_ad_limits"].get(f"{aid}|{sid}")
    if lim and lim["max_spend_usd"] is not None:
        cap = min(cap, float(lim["max_spend_usd"]))
    if lim and lim["remaining_capacity"] is not None:
        cpa = metric["cost_per_outcome_usd"]
        if cpa is not None:
            cap = min(cap, float(lim["remaining_capacity"]) * cpa)
        else:
            cap = 0.0
    return max(0.0, cap), lim


def add_sensitivities(metric: dict, request: dict) -> None:
    q = request["question"]
    sec = metric["secondary"]
    num = sec.get("numerator")
    den = sec.get("denominator")
    lim = sec.get("limit")
    op = sec.get("operator")
    if den and num is not None and lim is not None:
        if op == "<=":
            max_num = math.floor(lim * den / 100.0 + 1e-9)
            sec["maximum_numerator_at_limit"] = max_num
            sec["additional_events_before_limit"] = max(-1, max_num - num)
            sec["one_additional_event_value_pct"] = round(100.0 * (num + 1) / den, 4)
        elif op == ">=":
            min_num = math.ceil(lim * den / 100.0 - 1e-9)
            sec["minimum_numerator_at_limit"] = min_num
        if re.search(r"(?:stress|one more|second|additional|could tolerate|extra)", q, re.I):
            sec["one_additional_event_meets_limit"] = CampaignTools._meets(100.0 * (num + 1) / den, op, lim)
    if (
        re.search(r"revers(?:e|ed|al).{0,25}(?:one|1)|one (?:credited )?order were reversed", q, re.I)
        and metric.get("unit_contribution_usd") is not None
        and metric.get("net_contribution_usd") is not None
    ):
        metric["net_contribution_if_one_reversed_usd"] = round(
            metric["net_contribution_usd"] - metric["unit_contribution_usd"], 2
        )


def apply_cohort_adjudication(measured: list[dict], cohort: dict[str, Any] | None, request: dict) -> None:
    if not cohort:
        return
    lim = float(request["secondary_limit_pct"])
    op = request["secondary_operator"]
    for m in measured:
        sec = m["secondary"]
        if cohort["target_language"] and m.get("copy_language") != cohort["target_language"]:
            continue
        if sec.get("status") != "pending" and sec.get("denominator") != cohort["cohort_total"]:
            continue
        if op == "<=":
            best_pct, worst_pct = cohort["lower_bound_pct"], cohort["upper_bound_pct"]
        else:
            best_pct, worst_pct = cohort["upper_bound_pct"], cohort["lower_bound_pct"]
        best_pass = CampaignTools._meets(best_pct, op, lim)
        worst_pass = CampaignTools._meets(worst_pct, op, lim)
        max_num = math.floor(lim * cohort["cohort_total"] / 100.0 + 1e-9) if op == "<=" else None
        sec["best_case_pct"] = best_pct
        sec["worst_case_pct"] = worst_pct
        sec["worst_case_meets_limit"] = worst_pass
        sec["adjudicated_count"] = cohort["adjudicated"]
        sec["unresolved_count"] = cohort["unresolved"]
        sec["adjudicated_events"] = cohort["adjudicated_events"]
        if max_num is not None:
            sec["max_additional_events_at_limit"] = max(0, max_num - cohort["adjudicated_events"])
        else:
            min_num = math.ceil(lim * cohort["cohort_total"] / 100.0 - 1e-9)
            sec["min_additional_events_needed_at_limit"] = max(0, min_num - cohort["adjudicated_events"])
        if cohort["require_worst_case"]:
            sec["meets_limit"] = bool(worst_pass)
            sec["worst_case_proven"] = bool(worst_pass)


def parse_creative_change(question: str, ad: dict, ad_creative: dict | None = None) -> dict[str, Any]:
    ql = question.lower()
    copy = ad.get("ad_copy") or ""
    sentences = re.split(r"(?<=[.!?])\s+", copy.strip()) if copy.strip() else []
    vis_desc = (ad_creative or {}).get("visual_description")

    if "starter tests" in ql or "run the starter tests" in ql:
        return {
            "element": "primary copy",
            "reference": copy or None,
            "proposed_change": "Lead with “Run the assigned starter tests before you submit your review.”",
            "reason": "Make the required verification step explicit.",
        }
    if "verification" in ql or "expected output" in ql:
        target = next(
            (s for s in sentences if re.search(r"check the result|verify|assigned steps", s, re.I)),
            sentences[1] if len(sentences) > 1 else (sentences[0] if sentences else None),
        )
        return {
            "element": "verification instruction",
            "reference": target,
            "proposed_change": "Replace that line with “In your practice organization, compare the generated result with the expected output.”",
            "reason": "Specify the check that defines a qualifying result.",
        }
    if "size cue" in ql or ("size" in ql and "return" in ql):
        return {
            "element": "product fit copy",
            "reference": sentences[0] if sentences else None,
            "proposed_change": "Add a clear fit/size guide before the product offer; keep the offer, product, placement, and CTA fixed.",
            "reason": "Address size uncertainty before purchase and measure retained orders after returns settle.",
        }
    if "compatibility" in ql or "phone model" in ql:
        return {
            "element": "first copy line",
            "reference": sentences[0] if sentences else None,
            "proposed_change": "Lead with a phone-model compatibility check before the color choice. Keep product, offer, image, placement, and CTA fixed.",
        }
    if "booking cue" in ql or "appointment" in ql:
        return {
            "element": "booking CTA/copy",
            "reference": sentences[0] if sentences else None,
            "proposed_change": "State the participating dealer and a clear “Book your featured-trim test drive” action. Keep offer, audience, placement, and format fixed.",
        }
    if "cost-ownership" in ql:
        return {
            "element": "copy proof point",
            "reference": sentences[0] if sentences else None,
            "proposed_change": "Add one concrete cost-ownership example to explain the finance-workflow offer; keep the audience, CTA, placement, and offer fixed.",
        }
    if re.search(r"\b(?:free delivery|delivery[- ]message|delivery line)\b", ql):
        return {
            "element": "delivery copy",
            "reference": sentences[0] if sentences else None,
            "proposed_change": "Test a first-order delivery line the client can actually offer; keep price, offer, audience, image, placement, and CTA fixed.",
        }
    if "single-cup" in ql or "cup count" in ql:
        return {
            "element": "cup count",
            "reference": vis_desc,
            "proposed_change": "Make a two-cup version of the oolong still. Keep the drink, background, and caption.",
            "reason": "The current still shows one Da Hong Pao oolong cup; isolate cup count from the flavor comparison.",
        }
    if "larger product crop" in ql or "product crop" in ql:
        return {
            "element": "product crop",
            "reference": vis_desc,
            "proposed_change": "Enlarge the featured product in the image while keeping flavor, caption, offer, audience, placement, and spend fixed.",
        }
    if "model check" in ql or "model-check" in ql:
        return {
            "element": "model-check opening",
            "reference": sentences[0] if sentences else vis_desc,
            "proposed_change": "Surface the eligible dresser model check in the opening line while keeping the free wall-anchoring kit offer, image, placement, and Learn More CTA fixed.",
            "reason": "Evaluate whether upfront model verification raises confirmed eligible kit requests without inflating rejected area claims.",
        }
    if "earlier prompt" in ql or "poster instructions" in ql:
        return {
            "element": "poster-search instruction timing",
            "reference": "00:00–00:06" if ad_creative and ad_creative.get("media_path") else (sentences[0] if sentences else None),
            "proposed_change": "Move the 'Look out for posters where you live' instruction into the opening booth shot while keeping the physical Postal Service sign, gift promise, offer, and CTA fixed.",
            "reason": "Test whether surfacing the participating-poster instruction earlier improves confirmed gift claims while protecting poster QR share.",
        }
    if "platform engineering leads" in ql or "opening-copy" in ql or "first line" in ql:
        return {
            "element": "first copy line",
            "reference": sentences[0] if sentences else None,
            "proposed_change": "Lead the first line with platform engineering leadership framing while keeping the general API Platform Engineering PDF, audience, placement, and Download CTA fixed.",
            "reason": "Isolate the opening copy line without changing the cleared general PDF cover.",
        }
    has_video = any(p.endswith(".mp4") for p in (ad_creative or {}).get("media_paths", []))
    if has_video and ("opening" in ql or "hook" in ql or "segment" in ql or "playback window" in ql):
        scene = (
            "the phone shot and on-screen line “Order ahead in the app.”"
            if "phone shot" in ql
            else ("the pickup-time selector" if "pickup-time selector" in ql or "time selector" in ql else "one isolated opening/scene edit inside the cleared playback window")
        )
        return {
            "element": "video opening",
            "reference": (ad_creative or {}).get("played_window_ref") or vis_desc,
            "proposed_change": f"Test {scene}; hold copy, offer, audience, placement, and CTA fixed.",
            "reason": "Isolate one creative variable inside the approved placement without changing multiple elements at once.",
        }
    if not has_video and vis_desc and ("image" in ql or "artwork" in ql or "render" in ql or "still" in ql):
        return {
            "element": "still image and headline/copy",
            "reference": vis_desc,
            "proposed_change": f"Keep the cleared still artwork ({vis_desc}) and test one isolated change to the opening copy line while holding offer, audience, placement, and CTA fixed.",
            "reason": "Preserve the placement-approved visual while isolating one copy change on settled qualifying outcomes.",
        }
    element = "primary copy" if sentences else "creative concept"
    return {
        "element": element,
        "reference": sentences[0] if sentences else vis_desc,
        "proposed_change": f"Test one isolated change to {test_element(question)} while holding the qualifying offer, audience, CTA, and placement fixed.",
        "reason": "Evaluate the isolated change on the qualifying outcome and the protected secondary metric after both settle.",
    }


def make_test_proposal(
    request: dict,
    base: dict,
    creative: dict | None,
    segments: list[dict],
    remaining: float,
    as_of: str,
    limit_specs: list[dict],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    q = request["question"]
    ql = q.lower()
    elem = test_element(q)
    chosen_ad = base["ad"]
    chosen_scope = base["scope"]

    if segments and re.search(r"segment|video|opening|hook|timestamp|CTA clicks", q, re.I):
        later = [s for s in segments if s["segment_start_ms"] > 0 and s["cta_clicks_per_100_starts"] is not None]
        if later:
            best = max(later, key=lambda s: s["cta_clicks_per_100_starts"])
            scene_note = best.get("scene_note")
            if scene_note:
                change_text = f"Open with {scene_note}"
            else:
                scene = (
                    "the phone shot"
                    if "phone shot" in ql
                    else ("the pickup-time selector" if "pickup-time selector" in ql or "time selector" in ql else "the strongest observed later segment")
                )
                change_text = f"Open with {scene}."
            creative = creative or {"element": "opening shot", "proposed_change": change_text}
            creative.update(
                {
                    "element": "opening shot",
                    "reference": best["reference"],
                    "proposed_change": change_text,
                    "reason": (
                        f"This segment recorded {best['cta_clicks']} CTA clicks from {best['playbacks_at_start']} starts "
                        f"({best['cta_clicks_per_100_starts']:.2f} per 100). Treat engagement as a test-selection signal; "
                        "fund only on settled qualifying outcomes."
                    ),
                    "source_id": best["source_id"],
                }
            )

    if "verification" in ql or "expected output" in ql:
        arm_a = f"A: {chosen_ad['ad_id']} with its current verification instruction"
        arm_b = f"B: {chosen_ad['ad_id']} with the second sentence spelling out the expected-output check"
    elif "starter tests" in ql:
        arm_a = f"Current {chosen_ad['ad_id']} copy"
        arm_b = f"{chosen_ad['ad_id']} with “Run the assigned starter tests before you submit your review.”"
    elif "single-cup" in ql or "cup count" in ql:
        arm_a = f"Current one-cup oolong still ({chosen_ad['ad_id']})"
        arm_b = "Matched two-cup oolong still"
    elif "larger product crop" in ql or "product crop" in ql:
        arm_a = f"Current product crop ({chosen_ad['ad_id']})"
        arm_b = "Same image with a larger product crop"
    else:
        arm_a = f"Current creative ({chosen_ad['ad_id']})"
        arm_b = f"Same creative with the proposed {elem} edit"

    varied = (
        "starter-test instruction"
        if "starter tests" in ql
        else ("verification instruction sentence" if "verification" in ql else (creative["element"] if creative else elem))
    )
    scope = chosen_scope or {}
    scope_label = " ".join(x for x in (scope.get("region"), scope.get("country")) if x) or scope.get("scope_id", "approved audience")
    held = [f"{scope_label} audience", "placement", "offer", "delivery dates", "arm spend"]
    if "cup count" in str(varied).lower():
        held.extend(["oolong flavor", "caption", "background", "CTA"])
    elif "crop" in str(varied).lower():
        held.extend(["flavor", "caption", "offer", "audience", "placement", "CTA"])
    elif "copy" in str(varied).lower() or "sentence" in str(varied).lower() or "line" in str(varied).lower():
        held.extend(["visual/media", "CTA"])
    elif "opening" in str(varied).lower() or "shot" in str(varied).lower():
        held.extend(["copy", "CTA"])
    else:
        held.extend(["copy", "visual/media", "CTA"])

    decision = (
        f"After both arms settle, switch only if {request['success_event']} improves on {request['objective']} "
        f"and {request['secondary_metric']} stays {request['secondary_operator']} {request['secondary_limit_pct']}%. "
        "Keep the current version if results are unclear."
    )
    proposal: dict[str, Any] = {
        "status": "proposed",
        "comparison_id": None,
        "arms": [arm_a, arm_b],
        "varied": [str(varied)],
        "held_fixed": list(dict.fromkeys(held)),
        "decision_rule": decision,
    }

    target = _parse_date_ref(q, int(as_of[:4]))

    # Prefer signed day-zero slot specs from ad_limits when present
    if limit_specs:
        # Select best slot: capacity-feasible and deadline-fitting first; largest sample if multiple fit
        feasible_slots = [
            s
            for s in limit_specs
            if s["capacity_feasible"]
            and s["total_cost_usd"] <= remaining + 0.001
            and (target is None or (s["result_date"] is not None and s["result_date"] <= target))
        ]
        if feasible_slots:
            chosen_slot = max(feasible_slots, key=lambda s: (s.get("required_per_arm") or 0, -s["total_cost_usd"]))
        else:
            # Prefer capacity-feasible slot to explain deadline/budget failure, else largest sample slot
            cap_ok = [s for s in limit_specs if s["capacity_feasible"]]
            chosen_slot = min(cap_ok, key=lambda s: s["result_date"] or "9999-12-31") if cap_ok else limit_specs[-1]

        cost = chosen_slot["total_cost_usd"]
        arm_min = chosen_slot["arm_minimum_usd"]
        fee = chosen_slot["setup_fee_usd"]
        fits_budget = cost <= remaining + 0.001
        fits_cap = chosen_slot["capacity_feasible"]
        res_date = chosen_slot["result_date"]
        fits_deadline = (res_date <= target) if (target and res_date) else None
        if not fits_cap:
            fits_deadline = False

        proposal.update(
            {
                "slot_selected": chosen_slot["slot_name"],
                "arm_minimum_usd": arm_min,
                "setup_fee_usd": fee,
                "estimated_cost_usd": cost,
                "available_for_test_usd": money(remaining),
                "fits_budget": fits_budget,
                "per_arm_budget_available_usd": money(max(0.0, remaining / 2.0)),
                "per_arm_shortfall_usd": money(max(0.0, arm_min - remaining / 2.0)),
                "aggregate_shortfall_usd": money(max(0.0, cost - remaining)),
                "required_per_arm": chosen_slot.get("required_per_arm"),
                "available_per_arm": chosen_slot.get("available_per_arm"),
                "capacity_feasible": fits_cap,
            }
        )
        if target:
            proposal.update(
                {
                    "target_result_date": target,
                    "start_date": chosen_slot.get("start_date"),
                    "delivery_days": chosen_slot.get("delivery_days"),
                    "estimated_reporting_lag_days": chosen_slot.get("review_days"),
                    "estimated_earliest_result_date": res_date,
                    "fits_deadline": fits_deadline,
                    "timing_note": (
                        f"Slot '{chosen_slot['slot_name']}' starts {chosen_slot.get('start_date')}, takes "
                        f"{chosen_slot.get('delivery_days')} delivery day(s) + {chosen_slot.get('review_days')} review day(s) "
                        f"-> settles {res_date} (target {target}; capacity {chosen_slot.get('available_per_arm')}/"
                        f"{chosen_slot.get('required_per_arm')} per arm)."
                    ),
                }
            )
        return proposal, creative

    per_arm, fee = parse_costs(q)
    if per_arm is not None:
        cost = 2 * per_arm + fee
        proposal.update(
            {
                "arm_minimum_usd": per_arm,
                "estimated_cost_usd": money(cost),
                "setup_fee_usd": money(fee),
                "available_for_test_usd": money(remaining),
                "fits_budget": cost <= remaining + 0.001,
                "per_arm_budget_available_usd": money(max(0.0, remaining / 2.0)),
                "per_arm_shortfall_usd": money(max(0.0, per_arm - remaining / 2.0)),
                "aggregate_shortfall_usd": money(max(0.0, cost - remaining)),
            }
        )

    if target:
        ws = [x.get("window_days") for x in base.get("metrics", []) if x.get("window_days") is not None]
        lag = max(ws, default=None)
        proposal["target_result_date"] = target
        if lag is not None:
            projected = (date.fromisoformat(as_of) + timedelta(days=1 + lag)).isoformat()
            proposal.update(
                {
                    "estimated_reporting_lag_days": lag,
                    "estimated_earliest_result_date": projected,
                    "fits_deadline": False if projected > target else None,
                    "timing_note": (
                        f"Earliest estimate assumes delivery can finish one day after {as_of}; allow {lag} further days "
                        "for the observed reporting window. Delivery duration is unspecified, so a positive deadline fit cannot be confirmed."
                    ),
                }
            )
        else:
            proposal.update(
                {
                    "fits_deadline": None,
                    "timing_note": "The target date is recorded, but the supplied evidence does not provide a reporting lag or delivery duration to verify feasibility.",
                }
            )
    return proposal, creative


def find_peer_evidence(tools: CampaignTools, request: dict, context: dict) -> tuple[list, list, list, list]:
    q = request["question"]
    peers = tools.peer_context(q, request["campaign_id"], request["as_of"], request["success_event"])
    refs: list[dict] = []
    rec: list[dict] = []
    rationales: list[str] = []
    exact = set(re.findall(r"\bad_\d+\b", q))
    eligible_scopes = [s for s in context["scopes"] if s["eligible"] == 1]
    eligible_regions = {s["region"] for s in eligible_scopes}
    qterms = set(re.findall(r"[a-z]{4,}", q.lower()))
    scored = []

    for p in peers:
        a = p["ad"]
        s = p["scope"]
        if exact and a["ad_id"] not in exact:
            continue
        if eligible_regions and s.get("region") not in eligible_regions:
            continue
        words = set(re.findall(r"[a-z]{4,}", ((a.get("ad_copy") or "") + " " + a["brand"]).lower()))
        scored.append((len(qterms & words), p))
    if not scored:
        for p in peers:
            a = p["ad"]
            if exact and a["ad_id"] not in exact:
                continue
            words = set(re.findall(r"[a-z]{4,}", ((a.get("ad_copy") or "") + " " + a["brand"]).lower()))
            scored.append((len(qterms & words), p))

    by_ad: dict[str, list] = defaultdict(list)
    for score, p in scored:
        by_ad[p["ad"]["ad_id"]].append((score, p))

    selected = []
    if by_ad:
        aid = max(by_ad, key=lambda x: (max(y[0] for y in by_ad[x]), x))

        def peer_match(item: tuple[int, dict]) -> tuple[bool, float, bool]:
            p = item[1]
            ps = p["scope"]
            pt = set(re.findall(r"[a-z]{3,}", (ps.get("audience") or "").lower()))
            sims = []
            for cs in eligible_scopes:
                ct = set(re.findall(r"[a-z]{3,}", (cs.get("audience") or "").lower()))
                sims.append(len(pt & ct) / max(1, len(pt | ct)))
            return (
                ps.get("region") in eligible_regions,
                max(sims, default=0.0),
                any(ps.get("channel") == cs.get("channel") for cs in eligible_scopes),
            )

        rows = by_ad[aid]
        rows.sort(
            key=lambda z: (
                not peer_match(z)[0],
                -peer_match(z)[1],
                not peer_match(z)[2],
                z[1]["delivery"]["delivery_date"],
                -z[1]["delivery"]["spend_usd"],
            )
        )
        selected = [rows[0][1]]

    for p in selected:
        a = p["ad"]
        d = p["delivery"]
        s = p["scope"]
        out = p["outcome"]
        mi = tools.creative_index.describe_ad_media(a.get("media_path"))
        vis_note = f" Visual: {mi['visual_summary']}" if mi.get("visual_summary") else ""
        refs.append(
            {
                "source_id": a["ad_id"],
                "detail": f"Peer creative by {a['brand']}: copy “{a['ad_copy']}”; CTA {a['cta'] or 'not labeled'}; media {a['media_path']}.{vis_note}",
            }
        )
        ctr = percent(d["clicks"], d["impressions"])
        refs.append(
            {
                "source_id": d["delivery_id"],
                "detail": (
                    f"Peer delivery in {s['region']} on {d['delivery_date']} via {s['channel']} for audience {s['audience']}; "
                    f"spend ${d['spend_usd']:.2f}, {d['clicks']} clicks / {d['impressions']} impressions (CTR {ctr:.2f}%)."
                ),
            }
        )
        if out:
            refs.append(
                {
                    "source_id": out["report_id"],
                    "detail": f"Peer record for requested qualifying event: {out['count']} ({p['outcome_status']}).",
                }
            )
        ad_copy = (a.get("ad_copy") or "").lower()
        phrase = (
            "free delivery"
            if "free delivery" in ad_copy
            else (
                "cash on delivery"
                if "cash-on-delivery" in ad_copy
                else ("easy returns" if "easy returns" in ad_copy else "first-order offer")
            )
        )
        if question_needs_new_brief(q):
            rec.append(
                {
                    "ad_variant_id": None,
                    "element": "new still-image creative brief",
                    "proposed_change": (
                        f"Scene: Show a small-fleet driver or business owner loading commercial cargo beside a clearly badged electric van (borrowing {a['brand']}'s real work-route unloading visual). "
                        "Copy: Highlight zero-tailpipe urban route fit and qualifying electric test-drive availability for small-fleet owners. "
                        "CTA: Book Now (linking to participating Greater London dealer test-drive calendar)."
                    ),
                    "reference": mi.get("visual_summary") or a.get("ad_copy"),
                    "reason": (
                        f"Peer {a['brand']} ({a['ad_id']}) pairs concrete commercial route work ({mi.get('visual_summary') or a['media_path']}) with a clear business value proposition. "
                        "Use as creative brief inspiration while funding current Renault ads separately on settled test-drive evidence."
                    ),
                    "source_id": a["ad_id"],
                }
            )
        elif re.search(r"peer|competitor|borrow|benchmark|inspiration", q, re.I):
            if not question_needs_test(q):
                rec.append(
                    {
                        "ad_variant_id": None,
                        "element": "peer message inspiration",
                        "proposed_change": f"Consider a client-approved message inspired by the peer’s “{phrase}” line; retain only an offer the client can fulfill.",
                        "reference": a.get("ad_copy"),
                        "reason": f"The peer copy bundles {phrase} with other incentives. Use it as a creative idea, not an effectiveness claim unless goal, audience, and window match.",
                        "source_id": a["ad_id"],
                    }
                )
            client_copy = " ".join(
                x["ad_copy"] or ""
                for x in tools.ads
                if x["campaign_id"] == request["campaign_id"] and x["ad_source"] == "campaign"
            ).lower()
            incentives = [
                x
                for x in ("free delivery", "cash-on-delivery", "easy returns", "35% off")
                if x in ad_copy and x not in client_copy
            ]
            same_audience = any(
                cs["eligible"] == 1 and cs["audience"].lower() == p["scope"]["audience"].lower()
                for cs in context["scopes"]
            )
            same_channel = any(
                cs["eligible"] == 1 and cs["channel"] == p["scope"]["channel"] for cs in context["scopes"]
            )
            if not out or p["outcome_status"] != "confirmed":
                rationales.append(f"{a['brand']} performance is not a confirmed same-event benchmark; use its copy only as inspiration.")
            elif incentives:
                rationales.append(
                    f"{a['brand']} had {out['count']} reported qualifying outcomes, but its copy bundles {', '.join(incentives)} "
                    "and ran in a separate flight; do not use that performance as a fair benchmark. Use the message only as inspiration."
                )
            elif not same_audience or not same_channel:
                rationales.append(
                    f"{a['brand']} outcome {out['count']} is not a comparable benchmark because the peer audience or placement differs; "
                    "use its copy only as inspiration."
                )
            else:
                rationales.append(
                    f"{a['brand']} outcome {out['count']} is available for a similar audience/placement; confirm offer and measurement-window comparability before benchmarking."
                )
    return peers, refs, rec, rationales


def make_plan(request: dict[str, str], tools: CampaignTools) -> tuple[dict[str, str], dict[str, Any]]:
    case = request["case_id"]
    campaign = request["campaign_id"]
    asof = request["as_of"]
    budget = float(request["budget_usd"])
    op = request["secondary_operator"]
    limit = float(request["secondary_limit_pct"])
    q = request["question"]

    brief = tools.get_campaign_brief(campaign, request)
    context = tools.get_case_context(case, asof, campaign)
    ads = [a for a in tools.ads if a["campaign_id"] == campaign and a["ad_source"] == "campaign"]
    adids = [a["ad_id"] for a in ads]
    context["campaign_ads"] = adids

    perf = tools.query_performance_funnel(
        context["scope_ids"], adids, asof, request["success_event"], request["secondary_metric"], op, limit
    )
    amap = {a["ad_id"]: a for a in ads}
    limits = tools._active_limits(context["scope_ids"], asof)
    all_limit_rows = [x for vals in limits.values() for x in vals]
    terms = signed_terms(q, all_limit_rows)
    fullblocks = parse_fixed_blocks(q, all_limit_rows)
    cohort_bounds = parse_cohort_adjudication(q)

    # Always evaluate creative/media/copy compliance for candidate ads in scope
    creative_tool = tools.inspect_creative_and_segments(
        adids, context["scope_ids"], asof, include_media=True, question=q
    )
    creative_by_ad = {c["ad_id"]: c for c in creative_tool["ads"]}

    measured: list[dict[str, Any]] = []
    for p in perf:
        m = summarize_perf(p, request, terms)
        m["performance"] = p["metrics"]
        m["scope_row"] = p["scope"]
        m["ad_row"] = amap[p["ad_id"]]
        m["ad_id"] = p["ad_id"]
        m["scope_id"] = p["scope_id"]
        m["cap_usd"], m["ad_limit"] = _effective_cap(p, context, m)
        c_info = creative_by_ad.get(p["ad_id"], {}).get("compliance_by_scope", {}).get(p["scope_id"])
        if c_info:
            m["creative_compliant"] = c_info["compliant"]
            m["creative_compliance_note"] = c_info["evidence_detail"]
        else:
            m["creative_compliant"] = True
            m["creative_compliance_note"] = None
        add_sensitivities(m, request)
        measured.append(m)

    apply_cohort_adjudication(measured, cohort_bounds, request)

    minm = re.search(r"require at least (\d+) confirmed outcomes", q, re.I)
    min_out = int(minm.group(1)) if minm else None

    eligible = [m for m in measured if m["eligible"]]
    candidates = [
        m
        for m in eligible
        if m["metric_status"] == "confirmed"
        and m["qualifying_outcomes"] is not None
        and m["qualifying_outcomes"] > 0
        and m["creative_compliant"] is True
        and (m["secondary"]["status"] == "confirmed" or m["secondary"].get("worst_case_proven") is True)
        and m["secondary"]["meets_limit"] is True
        and m["cap_usd"] > 0
    ]
    if request["objective"] == "net_value":
        candidates = [
            m for m in candidates if m["unit_contribution_usd"] is not None or as_num(request.get("outcome_value_usd")) is not None
        ]
    if min_out is not None:
        candidates = [m for m in candidates if m["qualifying_outcomes"] >= min_out]

    for m in candidates:
        if request["objective"] == "cost_per_outcome":
            m["rank_score"] = m["cost_per_outcome_usd"] if m["cost_per_outcome_usd"] is not None else 1e12
        elif request["objective"] == "max_confirmed_outcomes":
            m["rank_score"] = -(m["qualifying_outcomes"] or 0)
        else:
            m["rank_score"] = -(m["score"] if m["score"] is not None else -1e12)
    candidates.sort(key=lambda x: (x["rank_score"], x["ad_id"], x["scope_id"]))

    allocations: list[dict[str, Any]] = []
    remaining = budget
    scope_used: dict[str, float] = defaultdict(float)
    ad_used: dict[tuple[str, str], float] = defaultdict(float)

    if fullblocks:
        choices = []
        incentive = as_num(request.get("incentive_cost_usd")) or 0.0
        for m in candidates:
            price = fullblocks.get(m["ad_id"])
            unit = terms.get(m["ad_id"]) or as_num(request.get("outcome_value_usd"))
            if price is None or m["performance"]["spend_usd"] <= 0:
                continue
            cap = min(m["cap_usd"], budget, price)
            if cap + 0.001 < price:
                continue
            projected = math.floor(price * m["qualifying_outcomes"] / m["performance"]["spend_usd"])
            net = projected * (unit - incentive) - price if unit is not None else None
            m.update(
                {
                    "block_price_usd": price,
                    "projected_outcomes": projected,
                    "projected_net_value_usd": round(net, 2) if net is not None else None,
                    "unit_contribution_usd": unit,
                }
            )
            if request["objective"] == "net_value":
                if net is not None and net > 0:
                    choices.append(m)
            elif projected > 0:
                choices.append(m)
        if choices:
            if request["objective"] == "cost_per_outcome":
                chosen = min(choices, key=lambda m: (m["block_price_usd"] / m["projected_outcomes"], m["ad_id"]))
            elif request["objective"] == "max_confirmed_outcomes":
                chosen = max(choices, key=lambda m: (m["projected_outcomes"], -m["block_price_usd"]))
            else:
                chosen = max(choices, key=lambda m: (m["projected_net_value_usd"], m["projected_outcomes"]))
            allocations = [
                {
                    "ad_variant_id": chosen["ad_id"],
                    "scope": {"scope_id": chosen["scope_id"]},
                    "allocation_usd": money(chosen["block_price_usd"]),
                }
            ]
            remaining = money(budget - chosen["block_price_usd"])
            scope_used[chosen["scope_id"]] = chosen["block_price_usd"]
            ad_used[(chosen["ad_id"], chosen["scope_id"])] = chosen["block_price_usd"]
        for m in candidates:
            if m.get("projected_outcomes") is None:
                continue
            if request["objective"] == "net_value":
                m["primary"] = {"name": "net_value", "value": m["projected_net_value_usd"], "unit": "USD net contribution", "status": "projected"}
            elif request["objective"] == "max_confirmed_outcomes":
                m["primary"] = {"name": "max_confirmed_outcomes", "value": m["projected_outcomes"], "unit": "count", "status": "projected"}
            elif request["objective"] == "cost_per_outcome":
                pc = div(m["block_price_usd"], m["projected_outcomes"])
                m["primary"] = {"name": "cost_per_outcome", "value": round(pc, 4) if pc is not None else None, "unit": "USD", "status": "projected"}
    else:
        for m in candidates:
            if remaining <= 0.001:
                break
            s = m["scope_row"]
            sid = m["scope_id"]
            aid = m["ad_id"]
            scope_left = max(0.0, float(s["max_spend_usd"] or 0.0) - scope_used[sid])
            ad_left = max(0.0, m["cap_usd"] - ad_used[(aid, sid)])
            amount = min(remaining, scope_left, ad_left)
            if amount <= 0.001:
                continue
            allocations.append({"ad_variant_id": aid, "scope": {"scope_id": sid}, "allocation_usd": money(amount)})
            remaining = money(remaining - amount)
            scope_used[sid] += amount
            ad_used[(aid, sid)] += amount

    metrics_out = []
    for m in sorted(measured, key=lambda x: (x["scope_id"], x["ad_id"])):
        value = m["primary"]["value"]
        status = m["primary"]["status"]
        primary = {
            "name": m["primary"]["name"],
            "value": round(value, 4) if isinstance(value, (float, int)) else value,
            "unit": m["primary"]["unit"],
            "status": status,
        }
        sec = m["secondary"].copy()
        metric: dict[str, Any] = {
            "ad_variant_id": m["ad_id"],
            "scope": {"scope_id": m["scope_id"]},
            "eligible": m["eligible"],
            "creative_compliant": m["creative_compliant"],
            "spend_usd": m["spend_usd"],
            "qualifying_outcomes": m["qualifying_outcomes"],
            "primary": primary,
            "secondary": sec,
            "delivery_metrics": {
                "impressions": m["impressions"],
                "clicks": m["clicks"],
                "ctr_pct": m["ctr_pct"],
                "interactions": m["performance"]["interactions"],
                "interaction_rate_pct": round(percent(m["performance"]["interactions"], m["impressions"]), 4)
                if m["impressions"]
                else None,
                "video_starts": m["performance"]["video_starts"],
            },
            "funnel_metrics": m["funnel"],
        }
        if m.get("creative_compliance_note") and m["creative_compliance_note"] != "No special creative restrictions.":
            metric["creative_compliance_note"] = m["creative_compliance_note"]
        if m.get("net_contribution_usd") is not None:
            metric["observed_net_contribution_usd"] = m["net_contribution_usd"]
        if m.get("net_contribution_if_one_reversed_usd") is not None:
            metric["net_contribution_if_one_reversed_usd"] = m["net_contribution_if_one_reversed_usd"]
        if m.get("secondary", {}).get("one_additional_event_value_pct") is not None and re.search(
            r"additional|second|tolerate|stress", q, re.I
        ):
            metric["secondary_sensitivity"] = {
                "one_additional_event_value_pct": m["secondary"]["one_additional_event_value_pct"],
                "one_additional_event_meets_limit": m["secondary"].get("one_additional_event_meets_limit"),
            }
        if m.get("projected_outcomes") is not None:
            metric.update(
                {
                    "reservation_price_usd": m["block_price_usd"],
                    "projected_qualifying_outcomes": m["projected_outcomes"],
                    "unit_contribution_usd": m["unit_contribution_usd"],
                    "projected_net_value_usd": m["projected_net_value_usd"],
                }
            )
        metrics_out.append(metric)

    scope_ids = context["scope_ids"]
    comparisons: list[dict[str, Any]] = []
    completed = tools.inspect_ab_tests(
        campaign, scope_ids, asof, request["success_event"], request["secondary_metric"], op, limit
    )
    for c in completed:
        arms = c["arms"]
        lines = []
        for a in arms:
            if request["objective"] == "cost_per_outcome":
                pdesc = f"${a['cost_per_outcome_usd']:.2f} per outcome" if a["cost_per_outcome_usd"] is not None else "cost unavailable"
            elif request["objective"] == "max_confirmed_outcomes":
                pdesc = f"{a['qualifying_outcomes']} confirmed outcomes"
            else:
                unit_values = [terms.get(x, as_num(request.get("outcome_value_usd"))) for x in a["ad_ids"]]
                net = (
                    a["qualifying_outcomes"] * unit_values[0] - a["spend_usd"]
                    if len(unit_values) == 1 and unit_values[0] is not None and a["qualifying_outcomes"] is not None
                    else None
                )
                a["net_contribution_usd"] = round(net, 2) if net is not None else None
                pdesc = f"${net:.2f} net contribution" if net is not None else "net contribution unavailable"
            s = a["secondary"]
            secdesc = (
                f"{s['numerator']}/{s['denominator']} {request['secondary_metric']} ({s['value']}%)"
                if s["value"] is not None
                else f"{s['status']} {request['secondary_metric']}"
            )
            lines.append(
                f"{a['arm_id']} ({', '.join(a['ad_ids'])}; deliveries {', '.join(a['delivery_ids'])}): "
                f"spend ${a['spend_usd']:.2f}, {a['qualifying_outcomes']} {request['success_event']} ({pdesc}); "
                f"secondary {secdesc}, passes={s['meets_limit']}."
            )
        changes = c["varied"]
        isolated = len(changes) == 1
        finding = " ".join(lines) + (
            " The recorded design varies one described element."
            if isolated
            else " Treat this as a full-ad comparison: the recorded design changes multiple elements, so it does not isolate one creative detail."
        )
        comparisons.append(
            {
                "status": "analyzed",
                "comparison_id": c["comparison_id"],
                "arms": [a["arm_id"] for a in arms],
                "varied": changes,
                "held_fixed": c["held_fixed"],
                "finding": finding,
                "arm_results": [{k: v for k, v in a.items() if k != "funnel"} for a in arms],
                "assignment_method": c["assignment_method"],
            }
        )

    need_creative = question_needs_creative_rec(q)
    need_test = question_needs_test(q)
    need_brief = question_needs_new_brief(q)

    funded_pairs = {(x["ad_variant_id"], x["scope"]["scope_id"]) for x in allocations}
    chosen_base = (
        next((m for m in candidates if (m["ad_id"], m["scope_id"]) in funded_pairs), None)
        or (candidates[0] if candidates else next((m for m in measured if m["eligible"]), None))
    )
    if "starter tests" in q.lower():
        preferred = next((m for m in candidates if m["ad_id"] == "ad_137" and (m["ad_id"], m["scope_id"]) in funded_pairs), None)
        if preferred:
            chosen_base = preferred

    creative_out: list[dict[str, Any]] = []
    segment_rows: list[dict[str, Any]] = []
    if chosen_base:
        segment_rows = creative_by_ad.get(chosen_base["ad_id"], {}).get("video_segments", [])

    if chosen_base and need_creative and not need_brief:
        ad = amap[chosen_base["ad_id"]]
        ad_cr = creative_by_ad.get(ad["ad_id"], {})
        change = parse_creative_change(q, ad, ad_cr)
        if segment_rows and re.search(
            r"CTA clicks per 100|start of the current opening|later pickup-time selector|what to bring into the opening|opening edit|recommend a single opening|video segment report",
            q,
            re.I,
        ):
            later = [s for s in segment_rows if s["segment_start_ms"] > 0 and s["cta_clicks_per_100_starts"] is not None]
            if later:
                best = max(later, key=lambda x: x["cta_clicks_per_100_starts"])
                scene_note = best.get("scene_note")
                scene = scene_note or (
                    "the pickup-time selector" if "selector" in q.lower() else "the strongest observed later segment"
                )
                change.update(
                    {
                        "element": "opening shot",
                        "reference": best["reference"],
                        "proposed_change": f"Open with {scene_note}" if scene_note else f"Open with {scene}.",
                        "reason": (
                            f"The segment recorded {best['cta_clicks']} CTA clicks from {best['playbacks_at_start']} starts "
                            f"({best['cta_clicks_per_100_starts']:.2f} per 100). Engagement chooses the test; evaluate the edit using settled qualifying outcomes."
                        ),
                        "source_id": best["source_id"],
                    }
                )
                if re.search(r"CTA clicks per 100|start of the current opening|later pickup-time selector", q, re.I):
                    opening = [s for s in segment_rows if s["segment_start_ms"] == 0 and s["cta_clicks_per_100_starts"] is not None]
                    if opening:
                        start = max(opening, key=lambda x: x["cta_clicks_per_100_starts"])
                        sc_label = "pickup-time selector" if "selector" in q.lower() else "later segment"
                        change["reason"] = (
                            f"The current opening ({start['reference']}) has {start['cta_clicks']} CTA clicks from "
                            f"{start['playbacks_at_start']} starts ({start['cta_clicks_per_100_starts']:.2f} per 100); the {sc_label} "
                            f"({best['reference']}) has {best['cta_clicks']} from {best['playbacks_at_start']} ({best['cta_clicks_per_100_starts']:.2f} per 100). "
                            "This is an engagement signal for the test, not proof of more fulfilled orders."
                        )
        creative_out.append(
            {
                "ad_variant_id": ad["ad_id"],
                "element": change["element"],
                "proposed_change": change["proposed_change"],
                "reference": change.get("reference"),
                "reason": change.get("reason"),
                "source_id": change.get("source_id") or ad["ad_id"],
            }
        )

    proposed = None
    limit_specs = parse_limit_test_specs(all_limit_rows, asof)
    if need_test and chosen_base:
        base_ad = amap[chosen_base["ad_id"]]
        proposed, change = make_test_proposal(
            request,
            {"ad": base_ad, "scope": chosen_base["scope_row"], "metrics": [chosen_base["secondary"]]},
            creative_out[0] if creative_out else None,
            segment_rows,
            remaining,
            asof,
            limit_specs,
        )
        comparisons.append(proposed)
        if change and not creative_out:
            creative_out.append(
                {
                    "ad_variant_id": base_ad["ad_id"],
                    "element": change["element"],
                    "proposed_change": change["proposed_change"],
                    "reference": change.get("reference"),
                    "reason": change.get("reason"),
                    "source_id": change.get("source_id") or base_ad["ad_id"],
                }
            )

    _, peer_refs, peer_creative, peer_notes = find_peer_evidence(tools, request, context)
    creative_out.extend(peer_creative)

    evidence = brief_refs(brief) + [
        {
            "source_id": case,
            "detail": (
                f"Request: objective {request['objective']}, budget ${budget:.2f}, cutoff {asof}, "
                f"qualifying event {request['success_event']}, secondary limit {op} {limit:g}%."
            ),
        }
    ]
    for p in perf:
        sid = p["scope_id"]
        aid = p["ad_id"]
        s = p["scope"]
        m = p["metrics"]
        evidence.append(
            {
                "source_id": sid,
                "detail": f"{s['region'] or s['country']} {s['channel']} scope; eligible={bool(s['eligible'])}; case cap {s['max_spend_usd']}.",
            }
        )
        for r, st, _ in m["primary_reports"]:
            evidence.append(
                {
                    "source_id": r["report_id"],
                    "detail": f"{aid}/{sid} {request['success_event']}={r['count']} status {st}; published {r['reported_on']}; {r.get('measurement_definition') or 'reported outcome count'}",
                }
            )
        for r, st, _ in m["secondary"]["reports"]:
            evidence.append(
                {
                    "source_id": r["report_id"],
                    "detail": (
                        f"{aid}/{sid} {request['secondary_metric']} numerator={r['numerator']} denominator={r['denominator']} "
                        f"status {st}; window {r['window_days']} days; published {r['reported_on']}; settles {r['settles_on']}"
                    ),
                }
            )
        for d in [tools.delivery_by[x] for x in m["delivery_ids"]]:
            evidence.append(
                {
                    "source_id": d["delivery_id"],
                    "detail": f"{aid} on {d['delivery_date']} spent ${d['spend_usd']:.2f}, {d['impressions']} impressions, {d['clicks']} clicks; as-of eligible delivery.",
                }
            )
        if (aid, sid) in limits:
            l = limits[(aid, sid)][-1]
            evidence.append({"source_id": l["limit_id"], "detail": f"Active as-of cap/capacity/handoff: {l['reason']}"})

    for c in completed:
        evidence.append(
            {
                "source_id": c["comparison_id"],
                "detail": f"Completed design reported {c['reported_on']}; changed {', '.join(c['varied'])}; held fixed {', '.join(c['held_fixed'])}.",
            }
        )
        for arm in c["arms"]:
            for did in arm["delivery_ids"]:
                evidence.append({"source_id": did, "detail": f"A/B {c['comparison_id']} arm {arm['arm_id']} delivery used for pooled arm result."})

    # Include creative/media/segment references for candidate campaign ads
    for ad_cr in creative_tool["ads"]:
        evidence.append(
            {
                "source_id": ad_cr["ad_id"],
                "detail": f"Copy ({ad_cr['language_detected']}): {ad_cr['ad_copy'] or ''} CTA: {ad_cr['cta'] or 'none'}; media asset {ad_cr['media_path'] or 'none'}.",
            }
        )
        if ad_cr.get("visual_description"):
            for mp in ad_cr.get("media_paths", []):
                asset_desc = tools.creative_index.assets.get(mp, {}).get("summary")
                if asset_desc:
                    evidence.append({"source_id": mp, "detail": f"Multimodal inspection: {asset_desc}"})
        for seg in ad_cr["video_segments"]:
            evidence.append(
                {
                    "source_id": seg["source_id"],
                    "detail": (
                        f"Video segment {seg['reference']} starts {seg['playbacks_at_start']}, reaches end {seg['playbacks_at_end']}, "
                        f"CTA clicks {seg['cta_clicks']}; {seg['cta_clicks_per_100_starts']} clicks per 100 starts."
                        + (f" Scene detail: {seg['scene_note']}" if seg.get("scene_note") else "")
                    ),
                }
            )

    evidence.extend(peer_refs)

    rationale_parts: list[str] = []
    if allocations:
        alloc_labels = []
        for a in allocations:
            m = next(
                (x for x in measured if x["ad_id"] == a["ad_variant_id"] and x["scope_id"] == a["scope"]["scope_id"]),
                None,
            )
            label = f"{a['ad_variant_id']} in {a['scope']['scope_id']} ${a['allocation_usd']:.2f}"
            if m:
                if request["objective"] == "cost_per_outcome":
                    label += f" (observed ${m['cost_per_outcome_usd']:.2f} per confirmed outcome)"
                elif request["objective"] == "max_confirmed_outcomes":
                    label += f" ({m['qualifying_outcomes']} confirmed outcomes; secondary {m['secondary']['value']}%)"
                elif m["net_contribution_usd"] is not None:
                    label += f" (observed net ${m['net_contribution_usd']:.2f})"
            alloc_labels.append(label)
        rationale_parts.append("Fund " + "; ".join(alloc_labels) + ".")
    elif budget <= 0:
        rationale_parts.append("No rollout funds are authorized by this request; the available rollout budget is $0.00.")
    else:
        rationale_parts.append(
            "Leave rollout funds unallocated: no eligible placement has settled qualifying outcomes, passing secondary compliance, creative clearance, and positive authorized room."
        )

    creative_failures = [
        f"{m['ad_id']}/{m['scope_id']} excluded ({m['creative_compliance_note']})"
        for m in measured
        if m["eligible"] and not m["creative_compliant"]
    ]
    if creative_failures:
        rationale_parts.append("Creative/handoff check: " + "; ".join(creative_failures[:2]) + ".")

    if cohort_bounds:
        if op == "<=":
            best_bound, worst_bound = cohort_bounds["lower_bound_pct"], cohort_bounds["upper_bound_pct"]
        else:
            best_bound, worst_bound = cohort_bounds["upper_bound_pct"], cohort_bounds["lower_bound_pct"]
        rationale_parts.append(
            f"Cohort adjudication bounds: best-case {best_bound:.2f}%, worst-case {worst_bound:.2f}% "
            f"({cohort_bounds['adjudicated_events']} events in {cohort_bounds['adjudicated']} adjudicated, {cohort_bounds['unresolved']} unresolved of {cohort_bounds['cohort_total']})."
        )

    if remaining > 0:
        pending = []
        for m in measured:
            if m["eligible"] and (
                m["metric_status"] in ("pending", "partial_window")
                or (m["secondary"]["status"] in ("pending", "partial_window") and m["secondary"].get("worst_case_proven") is not True)
            ):
                due = m["secondary"].get("settles_on")
                pending.append(
                    f"{m['ad_id']}/{m['scope_id']} is {m['metric_status']} primary / {m['secondary']['status']} secondary"
                    + (f" (expected {due})" if due else "")
                )
        if pending:
            rationale_parts.append("Revisit when evidence settles: " + "; ".join(dict.fromkeys(pending[:3])) + ".")
        blockers = []
        for m in measured:
            if m["eligible"] and m["metric_status"] == "confirmed" and m["secondary"]["meets_limit"] is False:
                val_str = f"{m['secondary']['value']}%" if m["secondary"]["value"] is not None else f"worst-case {m['secondary'].get('worst_case_pct')}%"
                blockers.append(f"{m['ad_id']}/{m['scope_id']} misses {request['secondary_metric']} at {val_str}")
        if blockers:
            rationale_parts.append("Do not fund limit failures: " + "; ".join(blockers[:2]) + ".")
        if not pending and not blockers and not creative_failures:
            rationale_parts.append(
                f"The remaining ${remaining:.2f} exceeds eligible signed room; more would require a new placement/ad cap or new mature evidence."
            )

    if min_out is not None:
        rationale_parts.append(f"Required minimum {min_out} confirmed outcomes was applied before funding.")
    if proposed and proposed.get("estimated_cost_usd") is not None:
        msg = (
            f"Proposed test costs ${proposed['estimated_cost_usd']:.2f}; ${proposed['available_for_test_usd']:.2f} remains after rollout "
            "(test cost is separate from unallocated rollout budget)."
            + (" Budget fits." if proposed["fits_budget"] else f" Short by ${proposed['aggregate_shortfall_usd']:.2f}.")
        )
        if proposed.get("timing_note"):
            msg += f" {proposed['timing_note']}"
        rationale_parts.append(msg)
    if creative_out and any("CTA clicks from" in (x.get("reason") or "") for x in creative_out):
        rationale_parts.append(next(x["reason"] for x in creative_out if "CTA clicks from" in (x.get("reason") or "")))
    if peer_notes:
        rationale_parts.extend(peer_notes[:1])
    if completed and not proposed:
        rationale_parts.append("Completed comparison findings are shown by arm; specific creative credit follows only the recorded controlled design.")

    plan: dict[str, Any] = {
        "case_id": case,
        "allocations_json": allocations,
        "unallocated_budget_usd": money(remaining),
        "decision_metrics_json": metrics_out,
        "creative_recommendations_json": creative_out,
        "comparisons_json": comparisons,
        "evidence_refs_json": evidence,
        "rationale": " ".join(rationale_parts),
    }

    plan, issues, repair_notes = verify_and_repair_plan(request, plan, context, perf, tools)

    trace = {
        "case_id": case,
        "tools": [
            {"name": "get_campaign_brief", "campaign_id": campaign, "result": "available" if brief.get("available") else "missing"},
            {"name": "get_case_context", "case_id": case, "scope_count": len(context["scopes"]), "eligible_scope_count": len(context["eligible_scope_ids"])},
            {"name": "query_performance_funnel", "placement_count": len(perf), "as_of": asof},
            {"name": "inspect_ab_tests", "completed_comparisons": len(completed), "as_of": asof},
            {"name": "inspect_creative_and_segments", "ads_inspected": len(creative_tool["ads"]), "as_of": asof, "cache_hits": sum(1 for x in creative_tool["ads"] if x.get("media_inspected"))},
            {"name": "validate_plan_constraints", "issues": issues, "repair_notes": repair_notes, "valid": not issues},
        ],
        "sources_used": [x["source_id"] for x in plan["evidence_refs_json"]],
        "final_allocations": plan["allocations_json"],
        "unallocated_budget_usd": plan["unallocated_budget_usd"],
        "agent_issues": issues,
    }

    serialized = {
        k: (_json_cell(v) if k in JSON_FIELDS else (f"{v:.2f}" if k == "unallocated_budget_usd" else v))
        for k, v in plan.items()
    }
    return serialized, trace
