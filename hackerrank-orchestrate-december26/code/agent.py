"""Hybrid Campaign Decision Agent combining deterministic SQLite analytics with Gemini synthesis."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from creative_inspector import CreativeInspector
from evidence_engine import DatasetStore, _round_clean, allocate_budget, evaluate_case
from gemini_client import GeminiClient


AGENT_SYSTEM_PROMPT = """You are Proof & Pace, a senior marketing campaign decision agent.
You receive deterministic, cutoff-verified evidence from SQLite (exact spend, qualifying outcomes,
secondary metric rates, spend caps, optimal budget allocations, completed A/B tests, video segment
metrics, ad copy, peer ads, and cached visual/video inspections).

STRICT RULES:
1. NEVER contradict or alter the verified numbers, allocations, unallocated_budget_usd, or limit checks.
   - Check `verified_allocations`, `scope_cap_usd` (0 means that scope is BLOCKED!), and total `primary.value`
     (e.g., total `net_value` in USD, NOT per-unit contribution alone!).
   - Your `rationale` MUST endorse the exact funded ad(s) and scope(s) in `verified_allocations` (unless
     `is_placement_approval_tie` is true, in which case endorse ONLY the ad(s) you select in `placement_approved_ad_ids`).
   - Unallocated budget stays HELD BACK — NEVER claim it is spent on a failing, pending, or ineligible ad.
2. PLACEMENT APPROVAL TIE-BREAK: ONLY when `is_placement_approval_tie` is true (two or more fundable
   candidates share the exact same primary metric value), inspect the question, `brief_excerpt`, `campaign_ads`
   (`ad_copy`, `cta`, and `visual_inspection`), and return `"placement_approved_ad_ids": ["ad_XX"]` listing ONLY
   the fundable ad_id(s) that satisfy the placement approval / signed production note / creative requirement.
   When `is_placement_approval_tie` is false, omit `placement_approved_ad_ids` (or return `null`).
3. Only include `creative_recommendations` when the client's question asks for a creative edit, new brief,
   opening-shot/copy/image recommendation, or follow-up creative test, OR when video segment/creative evidence
   directly motivates an edit. Otherwise return `[]`.
4. Only include `proposed_comparisons` when the client's question asks to propose/draft/sketch/evaluate a
   future A/B test or experiment, OR asks what to test next. Otherwise return `[]`.
5. Whenever the question mentions test prices (e.g., "$25 per arm", one-time production fees):
   - Set `estimated_cost_usd` = sum of both arms + any one-time fees.
   - Set `available_for_test_usd` = exact `unallocated_budget_usd` provided in the packet (or recalculated unallocated if placement tie-break changed allocations).
   - Set `fits_budget` = (`estimated_cost_usd <= available_for_test_usd`).
6. OMIT `fits_deadline` completely UNLESS the question explicitly asks whether a proposed test can settle
   or finish in time for a specific target date/deadline; when asked, account for delivery + reporting window days.
7. For any `analyzed_comparison_findings`, preserve the exact `comparison_id` and `arms`, cite primary &
   secondary results and limit status for each arm, and note any pending results.
8. In `rationale`, write 2 to 4 crisp, plain-English sentences that directly answer EVERY specific question
   or calculation asked by the user (e.g. exact shortfall, remaining room, max tolerable late orders,
   percentage-point gap, why an ineligible audience, scope cap=0, or pending report cannot be booked, or peer benchmark caveat).
9. Keep every string single-line (no raw newlines inside JSON strings).

Return a single JSON object with keys:
{
  "placement_approved_ad_ids": ["ad_XX"] or null,
  "creative_recommendations": [
    {"ad_variant_id": "ad_XX or null", "element": "...", "reference": "exact timestamp, quote, or visual detail (omit if none)", "proposed_change": "...", "reason": "...", "source_id": "ad_XX or segment_report_id"}
  ],
  "analyzed_comparison_updates": [
    {"comparison_id": "ab-test_XX", "varied": ["..."], "held_fixed": ["..."], "finding": "..."}
  ],
  "proposed_comparisons": [
    {
      "status": "proposed",
      "comparison_id": null,
      "arms": ["Arm A ...", "Arm B ..."],
      "varied": ["..."],
      "held_fixed": ["..."],
      "decision_rule": "...",
      "estimated_cost_usd": 50,
      "available_for_test_usd": 60,
      "fits_budget": true,
      "fits_deadline": true
    }
  ],
  "extra_evidence_refs": [
    {"source_id": "ad_XX or scope_XX", "detail": "..."}
  ],
  "rationale": "..."
}
Omit optional numeric/boolean keys (`estimated_cost_usd`, `available_for_test_usd`, `fits_budget`, `fits_deadline`)
from `proposed_comparisons` unless prices or test deadlines are specified in the request.
"""

CREATIVE_TRIGGER_RE = re.compile(
    r"\b(creative|copy|video|image|opening|opener|headline|cta|sentence|timestamp|scene|brief|"
    r"peer|competitor|rival|test|experiment|a/b|arm|edit|revise|cut|visual|frame|clip|caption|hook|"
    r"placement|approval|footage|sound|artwork|gallery|in-hand)\b",
    re.I,
)


def _has_tied_top_candidates(ev: Dict[str, Any]) -> bool:
    fundable = [c for c in ev["candidates"] if c["can_fund"] and c["dm_entry"]["primary"]["value"] is not None]
    if len(fundable) < 2:
        return False
    pvals = [c["dm_entry"]["primary"]["value"] for c in fundable]
    return len(set(pvals)) < len(pvals)


def _needs_creative_inspection(ev: Dict[str, Any]) -> bool:
    if ev["video_segments"] or ev["analyzed_comparisons"] or _has_tied_top_candidates(ev):
        return True
    return bool(CREATIVE_TRIGGER_RE.search(ev["question"]))


def _build_deterministic_rationale(ev: Dict[str, Any]) -> str:
    allocs = ev["allocations_json"]
    unalloc = ev["unallocated_budget_usd"]
    op = ev["secondary_operator"]
    lim = _round_clean(ev["secondary_limit_pct"])
    sec = ev["secondary_metric"].replace("_", " ")
    if not allocs:
        return (
            f"Hold all ${_round_clean(ev['budget_usd'])} unallocated as of {ev['as_of']}. "
            f"No eligible placement had both confirmed primary outcomes and confirmed {sec} meeting {op} {lim}%."
        )
    parts = [f"{a['ad_variant_id']} in {a['scope']['scope_id']} (${a['allocation_usd']})" for a in allocs]
    base = (
        f"Fund {', '.join(parts)} based on confirmed {ev['objective'].replace('_', ' ')} performance "
        f"that meets the {sec} limit ({op} {lim}%) as of {ev['as_of']}."
    )
    if float(unalloc) > 0:
        base += f" Leave ${unalloc} unallocated because remaining spend caps or evidence do not support additional rollout."
    return base


def _sanitize_proposed_comp(comp: Dict[str, Any], unallocated_usd: float) -> Optional[Dict[str, Any]]:
    if not isinstance(comp, dict):
        return None
    arms = [str(x).strip() for x in (comp.get("arms") or []) if str(x).strip()]
    varied = [str(x).strip() for x in (comp.get("varied") or []) if str(x).strip()]
    held_fixed = [str(x).strip() for x in (comp.get("held_fixed") or []) if str(x).strip()]
    rule = str(comp.get("decision_rule") or "").strip()
    if not arms or not varied or not rule:
        return None

    out: Dict[str, Any] = {
        "status": "proposed",
        "comparison_id": None,
        "arms": arms,
        "varied": varied,
        "held_fixed": held_fixed or ["audience", "placement", "offer"],
        "decision_rule": rule,
    }
    if comp.get("estimated_cost_usd") is not None:
        try:
            est = float(comp["estimated_cost_usd"])
            avail = float(unallocated_usd)
            out["estimated_cost_usd"] = _round_clean(est)
            out["available_for_test_usd"] = _round_clean(avail)
            out["fits_budget"] = bool(est <= avail + 1e-9)
        except (TypeError, ValueError):
            pass
    if isinstance(comp.get("fits_deadline"), bool):
        out["fits_deadline"] = comp["fits_deadline"]
    return out


def _sanitize_creative_rec(rec: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not isinstance(rec, dict):
        return None
    element = str(rec.get("element") or "").strip()
    change = str(rec.get("proposed_change") or "").strip()
    if not element or not change:
        return None
    ad_id = rec.get("ad_variant_id")
    if ad_id is not None:
        ad_id = str(ad_id).strip() or None
    out: Dict[str, Any] = {
        "ad_variant_id": ad_id,
        "element": element,
        "proposed_change": change,
    }
    if rec.get("reference"):
        out["reference"] = str(rec["reference"]).strip()
    if rec.get("reason"):
        out["reason"] = str(rec["reason"]).strip()
    if rec.get("source_id"):
        out["source_id"] = str(rec["source_id"]).strip()
    return out


def _compact_evidence_packet(
    store: DatasetStore,
    ev: Dict[str, Any],
    inspected_media: Dict[str, Any],
) -> Dict[str, Any]:
    """Build a token-efficient, complete structured prompt payload for Gemini synthesis."""
    # Include both eligible and ineligible candidates so LLM can explain traps (e.g., ineligible audience)
    cand_rows = []
    for c in ev["candidates"]:
        sc = c["scope"]
        row: Dict[str, Any] = {
            "ad_id": c["ad_id"],
            "scope_id": c["scope_id"],
            "eligible": c["eligible"],
            "region": sc.get("region") or sc.get("country"),
            "audience": sc.get("audience"),
            "platform": sc.get("platform"),
            "channel": sc.get("channel"),
            "language": sc.get("language"),
            "os": sc.get("os"),
            "scope_cap_usd": sc.get("max_spend_usd"),
            "spend_usd": _round_clean(c["spend_usd"]),
            "qualifying_outcomes": c["qualifying_outcomes"],
            "primary": c["dm_entry"]["primary"],
            "secondary": c["dm_entry"]["secondary"],
            "primary_settles_on": c["primary_settles_on"],
            "secondary_settles_on": c["secondary_settles_on"],
            "secondary_window_days": c["secondary_window_days"],
            "effective_limit": (
                {
                    "limit_id": c["effective_limit"]["limit_id"],
                    "max_spend_usd": c["effective_limit"]["max_spend_usd"],
                    "remaining_capacity": c["effective_limit"]["remaining_capacity"],
                    "effective_on": c["effective_limit"]["effective_on"],
                    "reason": c["effective_limit"]["reason"],
                }
                if c["effective_limit"]
                else None
            ),
            "funnel_counts": [
                {"event": f["event"], "count": f["count"]} for f in c["funnel_summary"][:2]
            ],
        }
        cand_rows.append(row)

    # Ads referenced in this case
    case_ad_ids = sorted({c["ad_id"] for c in ev["candidates"]})
    ads_info = []
    for aid in case_ad_ids:
        a = store.ads_by_id.get(aid)
        if a:
            ads_info.append({
                "ad_id": aid,
                "brand": a["brand"],
                "ad_source": a["ad_source"],
                "ad_copy": a["ad_copy"],
                "cta": a["cta"],
                "media_path": a["media_path"],
                "visual_inspection": inspected_media.get(aid),
            })

    peers_info = []
    for p in ev["peer_evidence"][:4]:
        oc = p.get("outcome_report")
        sr = p.get("secondary_report")
        peers_info.append({
            "ad_id": p["ad_id"],
            "brand": p["brand"],
            "ad_copy": p["ad_copy"],
            "cta": p["cta"],
            "spend_usd": p["spend_usd"],
            "outcomes": oc["count"] if oc else None,
            "secondary_pct": (
                _round_clean(100.0 * sr["numerator"] / sr["denominator"])
                if (sr and sr["numerator"] is not None and sr["denominator"] > 0)
                else None
            ),
            "visual_inspection": inspected_media.get(p["ad_id"]),
        })

    is_tie = _has_tied_top_candidates(ev)
    tied_fundable = [
        {"ad_id": c["ad_id"], "scope_id": c["scope_id"], "ad_cap_usd": _round_clean(c["ad_cap"]), "scope_cap_usd": _round_clean(c["scope_cap"])}
        for c in ev["candidates"]
        if c["can_fund"]
    ] if is_tie else []
    return {
        "case_id": ev["case_id"],
        "campaign_id": ev["campaign_id"],
        "question": ev["question"],
        "as_of": ev["as_of"],
        "decision_deadline": ev["decision_deadline"],
        "budget_usd": _round_clean(ev["budget_usd"]),
        "objective": ev["objective"],
        "success_event": ev["success_event"],
        "outcome_value_usd": ev["outcome_value_usd"],
        "incentive_cost_usd": ev["incentive_cost_usd"],
        "secondary_limit": f"{ev['secondary_metric']} {ev['secondary_operator']} {_round_clean(ev['secondary_limit_pct'])}%",
        "is_placement_approval_tie": is_tie,
        "tied_fundable_candidates": tied_fundable,
        "verified_allocations": (
            "TIE_BREAK_REQUIRED: Choose ONLY the ad_id(s) in tied_fundable_candidates whose copy, CTA, or visual_inspection strictly satisfies the placement approval / signed production note / creative requirement in the question and brief. Fund up to min(budget_usd, ad_cap_usd, scope_cap_usd) and leave any excess unallocated."
            if is_tie
            else ev["allocations_json"]
        ),
        "verified_unallocated_budget_usd": ev["unallocated_budget_usd"] if not is_tie else "COMPUTED_AFTER_TIE_BREAK",
        "candidates": cand_rows,
        "completed_ab_tests": ev["analyzed_comparisons"],
        "video_segment_metrics": ev["video_segments"],
        "campaign_ads": ads_info,
        "peer_ads": peers_info,
        "brief_excerpt": ev["brief"] if is_tie else ev["brief"][:900],
    }


def _finalize_case_from_parsed(
    ev: Dict[str, Any],
    parsed: Optional[Dict[str, Any]],
    tool_steps: List[Dict[str, Any]],
    llm_meta: Dict[str, Any],
    started_at: str,
    traces_dir: Optional[Path],
) -> Dict[str, Any]:
    """Merge Gemini structured fields onto deterministic SQLite outputs and write trace."""
    creative_recs: List[Dict[str, Any]] = []
    comparisons_out: List[Dict[str, Any]] = [
        {k: v for k, v in comp.items() if not k.startswith("_")}
        for comp in ev["analyzed_comparisons"]
    ]
    evidence_refs = list(ev["evidence_refs_json"])
    seen_refs = {r["source_id"] for r in evidence_refs}
    rationale = _build_deterministic_rationale(ev)

    allocations_final = list(ev["allocations_json"])
    unallocated_final = ev["unallocated_budget_usd"]

    if isinstance(parsed, dict):
        # Apply placement-approval creative gate ONLY on tied-top fundable cases
        if _has_tied_top_candidates(ev):
            raw_approved = parsed.get("placement_approved_ad_ids")
            if isinstance(raw_approved, list) and raw_approved:
                fundable_ids = {c["ad_id"] for c in ev["candidates"] if c["can_fund"]}
                approved_set = {str(x).strip() for x in raw_approved if str(x).strip() in fundable_ids}
                if approved_set:
                    allocations_final, unallocated_final = allocate_budget(
                        ev["candidates"], ev["scopes"], float(ev["budget_usd"]), allowed_ad_ids=approved_set
                    )

        raw_crecs = parsed.get("creative_recommendations")
        if isinstance(raw_crecs, list):
            for item in raw_crecs:
                clean = _sanitize_creative_rec(item)
                if clean:
                    creative_recs.append(clean)

        updates_by_id = {
            str(u.get("comparison_id")): u
            for u in (parsed.get("analyzed_comparison_updates") or [])
            if isinstance(u, dict) and u.get("comparison_id")
        }
        for comp in comparisons_out:
            upd = updates_by_id.get(comp["comparison_id"])
            if upd:
                if isinstance(upd.get("varied"), list) and upd["varied"]:
                    comp["varied"] = [str(x).strip() for x in upd["varied"] if str(x).strip()]
                if isinstance(upd.get("held_fixed"), list) and upd["held_fixed"]:
                    comp["held_fixed"] = [str(x).strip() for x in upd["held_fixed"] if str(x).strip()]
                if isinstance(upd.get("finding"), str) and upd["finding"].strip():
                    comp["finding"] = " ".join(upd["finding"].split())

        raw_props = parsed.get("proposed_comparisons")
        if isinstance(raw_props, list):
            for item in raw_props:
                clean = _sanitize_proposed_comp(item, float(unallocated_final))
                if clean:
                    comparisons_out.append(clean)

        for ref in parsed.get("extra_evidence_refs") or []:
            if isinstance(ref, dict):
                sid = str(ref.get("source_id") or "").strip()
                det = " ".join(str(ref.get("detail") or "").split())
                if sid and det and sid not in seen_refs:
                    seen_refs.add(sid)
                    evidence_refs.append({"source_id": sid, "detail": det})

        if isinstance(parsed.get("rationale"), str) and parsed["rationale"].strip():
            rationale = " ".join(parsed["rationale"].split())

    row = {
        "case_id": ev["case_id"],
        "allocations_json": json.dumps(allocations_final, ensure_ascii=False, separators=(",", ":")),
        "unallocated_budget_usd": str(unallocated_final),
        "decision_metrics_json": json.dumps(ev["decision_metrics_json"], ensure_ascii=False, separators=(",", ":")),
        "creative_recommendations_json": json.dumps(creative_recs, ensure_ascii=False, separators=(",", ":")),
        "comparisons_json": json.dumps(comparisons_out, ensure_ascii=False, separators=(",", ":")),
        "evidence_refs_json": json.dumps(evidence_refs, ensure_ascii=False, separators=(",", ":")),
        "rationale": rationale,
    }

    trace = {
        "case_id": ev["case_id"],
        "campaign_id": ev["campaign_id"],
        "as_of": ev["as_of"],
        "started_at": started_at,
        "completed_at": datetime.now(timezone.utc).isoformat(),
        "tool_steps": tool_steps,
        "llm_meta": llm_meta,
        "output_row": row,
    }

    if traces_dir is not None:
        traces_dir.mkdir(parents=True, exist_ok=True)
        (traces_dir / f"{ev['case_id']}.json").write_text(
            json.dumps(trace, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    return {"row": row, "trace": trace, "evidence": ev}


def _collect_media_for_ev(
    store: DatasetStore,
    ev: Dict[str, Any],
    inspector: Optional[CreativeInspector],
    allow_llm: bool,
) -> Dict[str, Any]:
    inspected_media: Dict[str, Any] = {}
    if not _needs_creative_inspection(ev) or inspector is None:
        return inspected_media
    target_ad_ids = set(a["ad_variant_id"] for a in ev["allocations_json"])
    if _has_tied_top_candidates(ev):
        for c in ev["candidates"]:
            if c["can_fund"]:
                target_ad_ids.add(c["ad_id"])
    for vs in ev["video_segments"]:
        target_ad_ids.add(vs["ad_id"])
    for ab in ev["analyzed_comparisons"]:
        for arm in ab.get("_arm_details", []):
            target_ad_ids.update(arm.get("ad_ids", []))
    if re.search(r"\b(peer|competitor|rival|benchmark)\b", ev["question"], re.I):
        for p in ev["peer_evidence"][:2]:
            target_ad_ids.add(p["ad_id"])
    if not target_ad_ids:
        for c in ev["candidates"][:2]:
            if c["eligible"]:
                target_ad_ids.add(c["ad_id"])
    for aid in sorted(target_ad_ids):
        ad = store.ads_by_id.get(aid)
        if ad and ad.get("media_path"):
            info = inspector.inspect_ad(ad, allow_llm=allow_llm)
            if info:
                inspected_media[aid] = {k: v for k, v in info.items() if k != "_meta"}
    return inspected_media


def run_case_agent(
    store: DatasetStore,
    req: Dict[str, Any],
    client: Optional[GeminiClient] = None,
    inspector: Optional[CreativeInspector] = None,
    use_llm: bool = True,
    traces_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Run the full tool-calling & reasoning pipeline for a single marketing request."""
    started_at = datetime.now(timezone.utc).isoformat()
    tool_steps: List[Dict[str, Any]] = []

    ev = evaluate_case(store, req)
    tool_steps.append({
        "tool": "sqlite_evidence_and_allocator",
        "as_of": ev["as_of"],
        "scopes_retrieved": len(ev["scopes"]),
        "candidates_evaluated": len(ev["candidates"]),
        "funded_placements": len(ev["allocations_json"]),
        "unallocated_budget_usd": ev["unallocated_budget_usd"],
        "completed_ab_tests": len(ev["analyzed_comparisons"]),
        "video_segment_groups": len(ev["video_segments"]),
    })

    inspected_media = _collect_media_for_ev(store, ev, inspector, allow_llm=use_llm)
    if inspected_media:
        tool_steps.append({
            "tool": "multimodal_creative_inspector",
            "ads_inspected": sorted(inspected_media.keys()),
        })

    parsed: Optional[Dict[str, Any]] = None
    llm_meta: Dict[str, Any] = {"skipped": True}
    if use_llm and client is not None and client.enabled:
        packet = _compact_evidence_packet(store, ev, inspected_media)
        prompt = (
            "Analyze this verified campaign decision packet and produce the structured JSON fields "
            "(creative_recommendations, analyzed_comparison_updates, proposed_comparisons, "
            "extra_evidence_refs, rationale).\n\n"
            + json.dumps(packet, ensure_ascii=False)
        )
        parsed, llm_meta = client.generate_json(
            prompt=prompt,
            system_instruction=AGENT_SYSTEM_PROMPT,
            purpose="case_synthesis",
        )
        tool_steps.append({"tool": "gemini_decision_synthesis", **llm_meta})

    return _finalize_case_from_parsed(ev, parsed, tool_steps, llm_meta, started_at, traces_dir)


BATCH_SYSTEM_SUFFIX = """

BATCH MODE INSTRUCTIONS:
You will receive a JSON object {"cases": [packet_1, packet_2, ...]}.
Return a SINGLE JSON object {"results": {"<case_id>": { ...single-case JSON schema... }, ...}}
containing one complete entry for EVERY case_id in the input array. Do not skip any case_id.
"""


def run_batch_agent(
    store: DatasetStore,
    reqs: List[Dict[str, Any]],
    client: Optional[GeminiClient] = None,
    inspector: Optional[CreativeInspector] = None,
    use_llm: bool = True,
    traces_dir: Optional[Path] = None,
) -> List[Dict[str, Any]]:
    """Evaluate a batch of cases deterministically, inspect cached media, and synthesize in 1 Gemini call."""
    started_at = datetime.now(timezone.utc).isoformat()
    prepared: List[Dict[str, Any]] = []
    packets: List[Dict[str, Any]] = []

    for req in reqs:
        ev = evaluate_case(store, req)
        steps: List[Dict[str, Any]] = [{
            "tool": "sqlite_evidence_and_allocator",
            "as_of": ev["as_of"],
            "scopes_retrieved": len(ev["scopes"]),
            "candidates_evaluated": len(ev["candidates"]),
            "funded_placements": len(ev["allocations_json"]),
            "unallocated_budget_usd": ev["unallocated_budget_usd"],
            "completed_ab_tests": len(ev["analyzed_comparisons"]),
            "video_segment_groups": len(ev["video_segments"]),
        }]
        # Use cached creative inspection (and inspect on-demand if uncached and needed)
        inspected_media = _collect_media_for_ev(store, ev, inspector, allow_llm=use_llm)
        if inspected_media:
            steps.append({
                "tool": "multimodal_creative_inspector",
                "ads_inspected": sorted(inspected_media.keys()),
            })
        prepared.append({"ev": ev, "steps": steps})
        packets.append(_compact_evidence_packet(store, ev, inspected_media))

    results_map: Dict[str, Any] = {}
    batch_meta: Dict[str, Any] = {"skipped": True}
    if use_llm and client is not None and client.enabled and packets:
        prompt = (
            f"Analyze these {len(packets)} verified campaign decision packets independently and return "
            '{"results": {"<case_id>": {creative_recommendations, analyzed_comparison_updates, '
            "proposed_comparisons, extra_evidence_refs, rationale}}} with one entry per case_id.\n\n"
            + json.dumps({"cases": packets}, ensure_ascii=False)
        )
        parsed_batch, batch_meta = client.generate_json(
            prompt=prompt,
            system_instruction=AGENT_SYSTEM_PROMPT + BATCH_SYSTEM_SUFFIX,
            purpose="batched_case_synthesis",
            timeout=120,
        )
        if isinstance(parsed_batch, dict):
            if isinstance(parsed_batch.get("results"), dict):
                results_map = parsed_batch["results"]
            elif all(k.startswith("case_") for k in parsed_batch.keys()):
                results_map = parsed_batch

    n = max(1, len(prepared))
    batch_ok = bool(batch_meta.get("ok"))
    per_in = round(batch_meta.get("input_tokens", 0) / n, 2) if batch_ok else 0.0
    per_out = round(batch_meta.get("output_tokens", 0) / n, 2) if batch_ok else 0.0
    per_thought = round(batch_meta.get("thought_tokens", 0) / n, 2) if batch_ok else 0.0
    batch_call_share = (1.0 / n) if batch_ok else 0.0

    outputs: List[Dict[str, Any]] = []
    for item, pkt in zip(prepared, packets):
        ev = item["ev"]
        cid = ev["case_id"]
        steps = list(item["steps"])
        case_parsed = results_map.get(cid)

        if isinstance(case_parsed, dict):
            case_meta: Dict[str, Any] = {
                "model": batch_meta.get("model"),
                "batch_size": n,
                "calls_share": batch_call_share,
                "ok": True,
                "apportioned_input_tokens": per_in,
                "apportioned_output_tokens": per_out,
                "apportioned_thought_tokens": per_thought,
            }
            steps.append({"tool": "gemini_batched_decision_synthesis", **case_meta})
        elif use_llm and client is not None and client.enabled:
            # Single-case fallback retry if a batch dropped or failed this case_id
            single_prompt = (
                "Analyze this verified campaign decision packet and produce the structured JSON fields "
                "(creative_recommendations, analyzed_comparison_updates, proposed_comparisons, "
                "extra_evidence_refs, rationale).\n\n"
                + json.dumps(pkt, ensure_ascii=False)
            )
            case_parsed, single_meta = client.generate_json(
                prompt=single_prompt,
                system_instruction=AGENT_SYSTEM_PROMPT,
                purpose="case_synthesis_fallback",
                timeout=90,
            )
            case_meta = {
                "model": single_meta.get("model"),
                "batch_size": 1,
                "calls_share": batch_call_share + (1.0 if single_meta.get("ok") else 0.0),
                "ok": isinstance(case_parsed, dict),
                "apportioned_input_tokens": per_in + float(single_meta.get("input_tokens", 0)),
                "apportioned_output_tokens": per_out + float(single_meta.get("output_tokens", 0)),
                "apportioned_thought_tokens": per_thought + float(single_meta.get("thought_tokens", 0)),
            }
            if not case_meta["ok"] and single_meta.get("error"):
                case_meta["error"] = single_meta["error"]
            steps.append({"tool": "gemini_decision_synthesis_fallback", **case_meta})
        else:
            case_meta = {"skipped": True, "ok": False}

        outputs.append(
            _finalize_case_from_parsed(
                ev,
                case_parsed if isinstance(case_parsed, dict) else None,
                steps,
                case_meta,
                started_at,
                traces_dir,
            )
        )
    return outputs
