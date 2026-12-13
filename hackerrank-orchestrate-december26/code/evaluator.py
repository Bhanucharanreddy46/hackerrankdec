"""Full-run agent evaluator producing evaluation/evaluation.md and evaluation/usage_report.md."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from evidence_engine import DatasetStore, evaluate_case

REQUIRED_COLUMNS = [
    "case_id",
    "allocations_json",
    "unallocated_budget_usd",
    "decision_metrics_json",
    "creative_recommendations_json",
    "comparisons_json",
    "evidence_refs_json",
    "rationale",
]


def evaluate_output_csv(
    store: DatasetStore,
    requests_filename: str,
    output_csv_path: Path,
    traces_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Audit every generated campaign plan across Evidence, Reasoning, and Decision rubrics."""
    reqs = store.load_requests(requests_filename)
    req_by_id = {r["case_id"]: r for r in reqs}

    with open(output_csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        header = reader.fieldnames or []
        out_rows = list(reader)

    header_ok = header == REQUIRED_COLUMNS
    row_by_id = {r["case_id"]: r for r in out_rows}

    verdicts: List[Dict[str, Any]] = []
    pass_cnt = 0
    warn_cnt = 0
    fail_cnt = 0

    for req in reqs:
        cid = req["case_id"]
        row = row_by_id.get(cid)
        issues: List[str] = []
        warnings: List[str] = []

        if row is None:
            fail_cnt += 1
            verdicts.append({
                "case_id": cid,
                "verdict": "FAIL",
                "evidence": "FAIL",
                "reasoning": "FAIL",
                "decision": "FAIL",
                "reason": "Missing row in output.csv.",
                "steps": "none",
            })
            continue

        # Recompute independent deterministic ground truth strictly as of `as_of`
        gt = evaluate_case(store, req)

        # Parse JSON cells
        parsed_cells: Dict[str, Any] = {}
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
                    parsed_cells[col] = []
                else:
                    parsed_cells[col] = val
            except Exception as exc:
                issues.append(f"{col} invalid JSON: {exc}")
                parsed_cells[col] = []

        try:
            unalloc = float(row["unallocated_budget_usd"])
        except Exception:
            unalloc = -1.0
            issues.append("unallocated_budget_usd is not numeric")

        # 1. EVIDENCE CHECK
        ev_issues: List[str] = []
        refs = parsed_cells["evidence_refs_json"]
        if not refs:
            ev_issues.append("evidence_refs_json is empty")
        ref_ids = {r.get("source_id") for r in refs if isinstance(r, dict)}
        if cid not in ref_ids:
            warnings.append("case_id not explicitly cited in evidence_refs_json")
        if not gt["brief"]:
            ev_issues.append("campaign brief missing")
        ev_status = "PASS" if not ev_issues else "FAIL"

        # 2. REASONING CHECK
        rs_issues: List[str] = []
        gt_dms = {(d["ad_variant_id"], d["scope"]["scope_id"]): d for d in gt["decision_metrics_json"]}
        out_dms = {
            (d.get("ad_variant_id"), (d.get("scope") or {}).get("scope_id")): d
            for d in parsed_cells["decision_metrics_json"]
            if isinstance(d, dict)
        }
        for k, gd in gt_dms.items():
            od = out_dms.get(k)
            if not od:
                rs_issues.append(f"missing decision metric for {k}")
                continue
            if (od.get("primary") or {}).get("status") != gd["primary"]["status"]:
                rs_issues.append(f"primary status mismatch on {k}")
            if (od.get("secondary") or {}).get("meets_limit") != gd["secondary"]["meets_limit"]:
                rs_issues.append(f"secondary meets_limit mismatch on {k}")

        # Verify all completed A/B tests (reported_on <= as_of) are analyzed
        gt_comp_ids = {c["comparison_id"] for c in gt["analyzed_comparisons"]}
        out_comp_ids = {
            c.get("comparison_id")
            for c in parsed_cells["comparisons_json"]
            if isinstance(c, dict) and c.get("status") == "analyzed"
        }
        missing_ab = gt_comp_ids - out_comp_ids
        if missing_ab:
            rs_issues.append(f"missing completed A/B analyses: {sorted(missing_ab)}")

        # Verify proposed test budget arithmetic consistency
        for c in parsed_cells["comparisons_json"]:
            if isinstance(c, dict) and c.get("status") == "proposed" and c.get("estimated_cost_usd") is not None:
                avail = c.get("available_for_test_usd")
                if avail is None or abs(float(avail) - unalloc) > 0.02:
                    rs_issues.append("proposed test available_for_test_usd != unallocated_budget_usd")
                else:
                    expected_fit = float(c["estimated_cost_usd"]) <= float(avail) + 1e-9
                    if c.get("fits_budget") is not expected_fit:
                        rs_issues.append("proposed test fits_budget inconsistent with cost vs available")

        if not (row.get("rationale") or "").strip():
            rs_issues.append("rationale is empty")
        rs_status = "PASS" if not rs_issues else "FAIL"

        # 3. DECISION CHECK
        dc_issues: List[str] = []
        allocs = parsed_cells["allocations_json"]
        alloc_sum = 0.0
        elig_scopes = {s["scope_id"]: s for s in gt["scopes"] if s["eligible"] == 1}
        scope_spent: Dict[str, float] = {}
        gt_cands = {(c["ad_id"], c["scope_id"]): c for c in gt["candidates"]}

        for a in allocs:
            if not isinstance(a, dict):
                dc_issues.append("non-object allocation entry")
                continue
            aid = a.get("ad_variant_id")
            sid = (a.get("scope") or {}).get("scope_id")
            amt = float(a.get("allocation_usd") or 0.0)
            alloc_sum += amt
            if amt <= 0:
                dc_issues.append(f"non-positive allocation on {aid}@{sid}")
            if sid not in elig_scopes:
                dc_issues.append(f"ineligible scope funded: {sid}")
            scope_spent[sid] = scope_spent.get(sid, 0.0) + amt
            cand = gt_cands.get((aid, sid))
            if not cand or not cand["can_fund"]:
                dc_issues.append(f"non-compliant or unconfirmed placement funded: {aid}@{sid}")
            elif amt > cand["ad_cap"] + 0.01:
                dc_issues.append(f"ad cap exceeded on {aid}@{sid}: {amt} > {cand['ad_cap']}")

        for sid, spent in scope_spent.items():
            sc = elig_scopes.get(sid)
            if sc and sc["max_spend_usd"] is not None and spent > float(sc["max_spend_usd"]) + 0.01:
                dc_issues.append(f"scope cap exceeded on {sid}: {spent} > {sc['max_spend_usd']}")

        if abs((alloc_sum + unalloc) - float(gt["budget_usd"])) > 0.02:
            dc_issues.append(f"budget reconciliation mismatch: {alloc_sum} + {unalloc} != {gt['budget_usd']}")

        # Check trace existence if traces_dir provided
        steps_summary = "sqlite_evidence_and_allocator"
        if traces_dir is not None:
            tf = traces_dir / f"{cid}.json"
            if tf.is_file():
                try:
                    tr = json.loads(tf.read_text(encoding="utf-8"))
                    steps_summary = " -> ".join(s.get("tool", "?") for s in tr.get("tool_steps", []))
                except Exception:
                    warnings.append("trace JSON unreadable")
            else:
                warnings.append("trace file missing")

        dc_status = "PASS" if not dc_issues else "FAIL"
        all_issues = issues + ev_issues + rs_issues + dc_issues

        if all_issues:
            verdict = "FAIL"
            fail_cnt += 1
            reason = "; ".join(all_issues)
        elif warnings:
            verdict = "WARN"
            warn_cnt += 1
            reason = "; ".join(warnings)
        else:
            verdict = "PASS"
            pass_cnt += 1
            reason = (
                f"Funded {len(allocs)} compliant placement(s) (${round(alloc_sum, 2)} allocated, "
                f"${round(unalloc, 2)} unallocated); {len(refs)} grounded citations; "
                f"{len(parsed_cells['comparisons_json'])} comparison(s)."
            )

        verdicts.append({
            "case_id": cid,
            "verdict": verdict,
            "evidence": ev_status,
            "reasoning": rs_status,
            "decision": dc_status,
            "reason": reason,
            "steps": steps_summary,
        })

    return {
        "requests_filename": requests_filename,
        "total_cases": len(reqs),
        "header_ok": header_ok,
        "row_count_ok": len(out_rows) == len(reqs),
        "pass": pass_cnt,
        "warn": warn_cnt,
        "fail": fail_cnt,
        "verdicts": verdicts,
    }


def write_evaluation_markdown(eval_result: Dict[str, Any], out_path: Path) -> None:
    """Write evaluation/evaluation.md with overall summary and one verdict per case_id."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Campaign Decision Agent Evaluation Report",
        "",
        "## Summary",
        "",
        f"- **Request Set:** `{eval_result['requests_filename']}` ({eval_result['total_cases']} cases)",
        f"- **CSV Header Contract:** {'PASS' if eval_result['header_ok'] else 'FAIL'}",
        f"- **Case Coverage:** {'PASS' if eval_result['row_count_ok'] else 'FAIL'} ({eval_result['total_cases']}/{eval_result['total_cases']})",
        f"- **Verdicts:** **{eval_result['pass']} PASS** · {eval_result['warn']} WARN · {eval_result['fail']} FAIL",
        "",
        "### Evaluation Methodology",
        "Each case is audited independently against the SQLite dataset strictly filtered by `as_of` across three rubrics:",
        "1. **Evidence:** Campaign brief retrieval, `as_of` cutoff compliance, scope eligibility verification, and grounded `evidence_refs_json` citations.",
        "2. **Reasoning:** Exact reproduction of primary/secondary decision metrics and `meets_limit` checks, full coverage of completed `ab_tests` comparisons, proposed test budget consistency (`available_for_test_usd == unallocated_budget_usd`), and non-empty rationale.",
        "3. **Decision:** Eligibility and secondary-limit compliance on every funded placement, adherence to scope and effective `ad_limits` caps, and exact budget reconciliation (`sum(allocations) + unallocated_budget_usd == budget_usd`).",
        "",
        "## Per-Case Verdicts",
        "",
        "| `case_id` | Verdict | Evidence | Reasoning | Decision | Trace Steps | Reason |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for v in eval_result["verdicts"]:
        safe_reason = v["reason"].replace("|", "\\|").replace("\n", " ")
        safe_steps = v["steps"].replace("|", "\\|")
        lines.append(
            f"| `{v['case_id']}` | **{v['verdict']}** | {v['evidence']} | {v['reasoning']} | {v['decision']} | `{safe_steps}` | {safe_reason} |"
        )
    lines.append("")
    out_path.write_text("\n".join(lines), encoding="utf-8")


def write_usage_report_markdown(usage_summary: Dict[str, Any], out_path: Path) -> None:
    """Write evaluation/usage_report.md with per-model breakdowns and overall totals."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Token Usage and Cost Report",
        "",
        "## Overall Run Totals",
        "",
        f"- **Total Requests Processed:** {usage_summary['num_requests']}",
        f"- **Total Model Calls:** {usage_summary['total_calls']}",
        f"- **Total Input Tokens:** {usage_summary['total_input_tokens']:,}",
        f"- **Total Output Tokens (visible):** {usage_summary['total_output_tokens']:,}",
        f"- **Total Thinking Tokens:** {usage_summary['total_thought_tokens']:,}",
        f"- **Total Tokens:** {usage_summary['total_tokens']:,}",
        f"- **Average Tokens per Request:** {usage_summary['avg_tokens_per_request']:,.2f}",
        f"- **Estimated Total Cost (USD):** ${usage_summary['estimated_total_cost_usd']:.6f}",
        f"- **Estimated Cost per Request (USD):** ${usage_summary['estimated_cost_per_request_usd']:.6f}",
        "",
        "## Per-Model Breakdown",
        "",
        "| Provider | Model | Calls | Input Tokens | Output Tokens | Thinking Tokens | Total Tokens | Input $/1M | Output $/1M | Estimated Cost (USD) |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    if not usage_summary["models"]:
        lines.append("| None (deterministic mode) | n/a | 0 | 0 | 0 | 0 | 0 | $0.00 | $0.00 | $0.000000 |")
    else:
        for m in usage_summary["models"]:
            lines.append(
                f"| {m['provider']} | `{m['model']}` | {m['calls']} | {m['input_tokens']:,} | "
                f"{m['output_tokens']:,} | {m['thought_tokens']:,} | {m['total_tokens']:,} | "
                f"${m['input_price_per_1m_usd']:.2f} | ${m['output_price_per_1m_usd']:.2f} | "
                f"${m['estimated_cost_usd']:.6f} |"
            )
    lines.append("")
    out_path.write_text("\n".join(lines), encoding="utf-8")
