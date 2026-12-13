"""Deterministic constraint, provenance, and feasibility verifier with bounded self-repair."""
from __future__ import annotations

import json
import re
from typing import Any


def verify_and_repair_plan(
    request: dict[str, Any],
    plan: dict[str, Any],
    context: dict[str, Any],
    performance: list[dict[str, Any]],
    tools: Any,
) -> tuple[dict[str, Any], list[str], list[str]]:
    """Verify all plan invariants; apply deterministic repairs if any invariant trips."""
    repair_notes: list[str] = []
    budget = float(request["budget_usd"])

    # 1. Deduplicate evidence references deterministically and prune any post-cutoff or unknown refs
    as_of = request["as_of"]
    dedup_refs: list[dict[str, Any]] = []
    seen_refs: set[tuple[str, str]] = set()
    for ref in plan.get("evidence_refs_json", []):
        sid = ref.get("source_id")
        detail = ref.get("detail", "")
        if not sid:
            continue
        if sid in tools.delivery_by and tools.delivery_by[sid]["delivery_date"] > as_of:
            repair_notes.append(f"pruned post-cutoff delivery ref {sid}")
            continue
        k = (sid, detail)
        if k not in seen_refs:
            seen_refs.add(k)
            dedup_refs.append({"source_id": sid, "detail": detail})
    plan["evidence_refs_json"] = dedup_refs

    # 2. Ensure every creative recommendation source_id is cited in evidence_refs_json
    ref_ids = {r["source_id"] for r in plan["evidence_refs_json"]}
    for cr in plan.get("creative_recommendations_json", []):
        sid = cr.get("source_id")
        if sid and sid not in ref_ids:
            if sid in tools.ad_by:
                ad = tools.ad_by[sid]
                plan["evidence_refs_json"].append(
                    {
                        "source_id": sid,
                        "detail": f"Ad {sid} copy: {ad.get('ad_copy') or ''}; CTA: {ad.get('cta') or 'none'}.",
                    }
                )
                ref_ids.add(sid)
                repair_notes.append(f"added missing evidence ref for creative source {sid}")

    # 3. Validate all constraints via CampaignTools
    issues = tools.validate_plan_constraints(request, plan, context, performance)
    if issues:
        # Deterministic repair: revoke non-compliant or over-budget rollout allocations
        plan["allocations_json"] = []
        plan["unallocated_budget_usd"] = round(budget + 1e-9, 2)
        plan["rationale"] = (
            "Allocation guardrail withheld the rollout because: "
            + "; ".join(issues)
            + ". Revisit after resolving eligibility, creative compliance, cap, or evidence support."
        )
        for comp in plan.get("comparisons_json", []):
            if comp.get("status") == "proposed" and comp.get("estimated_cost_usd") is not None:
                avail = round(budget + 1e-9, 2)
                cost = float(comp["estimated_cost_usd"])
                arm_min = float(comp.get("arm_minimum_usd") or 0.0)
                comp.update(
                    {
                        "available_for_test_usd": avail,
                        "fits_budget": cost <= avail + 0.001,
                        "aggregate_shortfall_usd": round(max(0.0, cost - avail) + 1e-9, 2),
                        "per_arm_budget_available_usd": round(avail / 2.0 + 1e-9, 2),
                        "per_arm_shortfall_usd": round(max(0.0, arm_min - avail / 2.0) + 1e-9, 2),
                    }
                )
        repair_notes.append("withheld rollout allocations after guardrail violation")

    # 4. Ensure all JSON fields are valid lists of dicts
    for jcol in (
        "allocations_json",
        "decision_metrics_json",
        "creative_recommendations_json",
        "comparisons_json",
        "evidence_refs_json",
    ):
        val = plan.get(jcol)
        if not isinstance(val, list) or any(not isinstance(x, dict) for x in val):
            plan[jcol] = []
            repair_notes.append(f"reset malformed {jcol} to []")

    # Re-run validation post-repair to confirm clean state
    post_issues = tools.validate_plan_constraints(request, plan, context, performance)
    return plan, post_issues, repair_notes
