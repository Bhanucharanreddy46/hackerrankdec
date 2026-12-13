#!/usr/bin/env python3
"""Entry point for the Proof & Pace HackerRank Orchestrate Campaign Decision Agent & Evaluator.

Usage:
    # Full 500-case scored run -> writes output.csv + code/traces/ + code/evaluation/{evaluation,usage_report}.md
    python3 code/main.py

    # 37-case worked sample benchmark -> compares against dataset/sample_output.csv
    python3 code/main.py --sample
"""

from __future__ import annotations

import argparse
import concurrent.futures
import csv
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

CODE_DIR = Path(__file__).resolve().parent
REPO_ROOT = CODE_DIR.parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from agent import run_batch_agent, run_case_agent
from creative_inspector import CreativeInspector
from evaluator import REQUIRED_COLUMNS, evaluate_output_csv, write_evaluation_markdown, write_usage_report_markdown
from evidence_engine import DatasetStore
from gemini_client import DEFAULT_MEDIA_MODEL, DEFAULT_MODEL, GeminiClient, UsageTracker


def write_output_csv(rows: List[Dict[str, Any]], out_path: Path) -> None:
    """Write UTF-8 LF CSV matching the exact required column order."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="\n", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=REQUIRED_COLUMNS, lineterminator="\n")
        writer.writeheader()
        for r in rows:
            writer.writerow({col: r[col] for col in REQUIRED_COLUMNS})


def benchmark_against_sample(generated_csv: Path, expected_csv: Path) -> Dict[str, Any]:
    """Compare generated sample plans against the 37 worked reference plans."""
    with open(generated_csv, newline="", encoding="utf-8") as f:
        gen = {r["case_id"]: r for r in csv.DictReader(f)}
    with open(expected_csv, newline="", encoding="utf-8") as f:
        exp = {r["case_id"]: r for r in csv.DictReader(f)}

    total = len(exp)
    alloc_exact = 0
    unalloc_exact = 0
    dm_exact = 0
    crec_presence = 0
    comp_presence = 0

    for cid, e in exp.items():
        g = gen.get(cid)
        if not g:
            continue
        ga = sorted((a["ad_variant_id"], a["scope"]["scope_id"], round(float(a["allocation_usd"]), 2)) for a in json.loads(g["allocations_json"]))
        ea = sorted((a["ad_variant_id"], a["scope"]["scope_id"], round(float(a["allocation_usd"]), 2)) for a in json.loads(e["allocations_json"]))
        if ga == ea:
            alloc_exact += 1
        if abs(float(g["unallocated_budget_usd"]) - float(e["unallocated_budget_usd"])) < 0.01:
            unalloc_exact += 1

        edms = {(d["ad_variant_id"], d["scope"]["scope_id"]): d for d in json.loads(e["decision_metrics_json"])}
        gdms = {(d["ad_variant_id"], d["scope"]["scope_id"]): d for d in json.loads(g["decision_metrics_json"])}
        ok_dm = True
        for k, ed in edms.items():
            gd = gdms.get(k)
            if not gd or gd["primary"]["status"] != ed["primary"]["status"] or gd["secondary"]["meets_limit"] != ed["secondary"]["meets_limit"]:
                ok_dm = False
                break
        if ok_dm:
            dm_exact += 1

        if bool(json.loads(g["creative_recommendations_json"])) == bool(json.loads(e["creative_recommendations_json"])):
            crec_presence += 1
        if bool(json.loads(g["comparisons_json"])) == bool(json.loads(e["comparisons_json"])):
            comp_presence += 1

    return {
        "total": total,
        "allocations_exact": alloc_exact,
        "unallocated_exact": unalloc_exact,
        "decision_metrics_exact": dm_exact,
        "creative_rec_trigger_match": crec_presence,
        "comparison_trigger_match": comp_presence,
    }


def _load_resumed_trace(traces_dir: Path, case_id: str) -> Dict[str, Any] | None:
    tf = traces_dir / f"{case_id}.json"
    if not tf.is_file():
        return None
    try:
        tr = json.loads(tf.read_text(encoding="utf-8"))
        if tr.get("llm_meta", {}).get("ok") and isinstance(tr.get("output_row"), dict):
            return {"row": tr["output_row"], "trace": tr}
    except Exception:
        return None
    return None


def _aggregate_full_run_usage(
    store: DatasetStore,
    results_by_idx: Dict[int, Dict[str, Any]],
    inspector: CreativeInspector,
    num_requests: int,
) -> Dict[str, Any]:
    """Build exact end-to-end UsageTracker summary from all traces + referenced cached media."""
    agg = UsageTracker()
    seen_media_paths: set[str] = set()
    by_model_float: Dict[str, Dict[str, float]] = {}

    for idx in range(num_requests):
        tr = results_by_idx[idx]["trace"]
        lm = tr.get("llm_meta") or {}
        model = lm.get("model")
        if model and lm.get("ok"):
            m = by_model_float.setdefault(model, {"calls": 0.0, "in": 0.0, "out": 0.0, "th": 0.0})
            if "apportioned_input_tokens" in lm:
                m["calls"] += float(lm.get("calls_share", 1.0 / max(1, int(lm.get("batch_size", 1)))))
                m["in"] += float(lm.get("apportioned_input_tokens", 0.0))
                m["out"] += float(lm.get("apportioned_output_tokens", 0.0))
                m["th"] += float(lm.get("apportioned_thought_tokens", 0.0))
            else:
                m["calls"] += 1.0
                m["in"] += float(lm.get("input_tokens", 0.0))
                m["out"] += float(lm.get("output_tokens", 0.0))
                m["th"] += float(lm.get("thought_tokens", 0.0))

        for step in tr.get("tool_steps", []):
            if step.get("tool") == "multimodal_creative_inspector":
                for aid in step.get("ads_inspected") or []:
                    ad = store.ads_by_id.get(aid)
                    mp = (ad or {}).get("media_path")
                    if mp and mp not in seen_media_paths:
                        seen_media_paths.add(mp)
                        cached = inspector.get_by_media_path(mp)
                        cm = (cached or {}).get("_meta") or {}
                        if cm.get("model") and cm.get("ok"):
                            agg.record(
                                cm["model"],
                                int(cm.get("input_tokens", 0)),
                                int(cm.get("output_tokens", 0)),
                                int(cm.get("thought_tokens", 0)),
                                purpose="creative_inspection",
                            )

    for model, vals in by_model_float.items():
        n_calls = max(1, int(round(vals["calls"])))
        in_tot = int(round(vals["in"]))
        out_tot = int(round(vals["out"]))
        th_tot = int(round(vals["th"]))
        # Record once with exact totals and adjust call count cleanly
        agg.record(model, in_tot, out_tot, th_tot, purpose="decision_synthesis")
        agg.by_model[model]["calls"] += (n_calls - 1)
        agg.by_model[model]["by_purpose"]["decision_synthesis"]["calls"] += (n_calls - 1)

    return agg.summary(num_requests)


def _precache_needed_media(
    store: DatasetStore,
    reqs: List[Dict[str, Any]],
    inspector: CreativeInspector,
    workers: int,
) -> None:
    """Inspect all unique uncached media files referenced by the request set."""
    import re
    from agent import _needs_creative_inspection
    from evidence_engine import evaluate_case

    path_to_ad: Dict[str, Dict[str, Any]] = {}
    for req in reqs:
        ev = evaluate_case(store, req)
        if not _needs_creative_inspection(ev):
            continue
        t = set(a["ad_variant_id"] for a in ev["allocations_json"])
        for vs in ev["video_segments"]:
            t.add(vs["ad_id"])
        for ab in ev["analyzed_comparisons"]:
            for arm in ab.get("_arm_details", []):
                t.update(arm.get("ad_ids", []))
        if re.search(r"\b(peer|competitor|rival|benchmark)\b", ev["question"], re.I):
            for p in ev["peer_evidence"][:2]:
                t.add(p["ad_id"])
        if not t:
            for c in ev["candidates"][:2]:
                if c["eligible"]:
                    t.add(c["ad_id"])
        for aid in sorted(t):
            ad = store.ads_by_id.get(aid)
            if ad and ad.get("media_path"):
                mp = ad["media_path"].strip()
                if mp and inspector.get_by_media_path(mp) is None and mp not in path_to_ad:
                    path_to_ad[mp] = ad

    todo = list(path_to_ad.values())
    print(f"[Proof & Pace] Pre-caching {len(todo)} unique uncached media asset(s)...", flush=True)
    if not todo:
        return
    t0 = time.time()
    done = 0
    ok = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futs = [pool.submit(inspector.inspect_ad, ad, True) for ad in todo]
        for fut in concurrent.futures.as_completed(futs):
            res = fut.result()
            done += 1
            if res is not None:
                ok += 1
            if done % 5 == 0 or done == len(todo):
                print(f"  media cached {done}/{len(todo)} (ok={ok}, {time.time() - t0:.1f}s)", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Proof & Pace Campaign Decision Agent & Evaluator")
    parser.add_argument("--dataset", type=Path, default=REPO_ROOT / "dataset", help="Path to dataset/ directory")
    parser.add_argument("--output", type=Path, default=None, help="Output CSV path (default: output.csv at repo root)")
    parser.add_argument("--sample", action="store_true", help="Run on 37 sample requests and benchmark against sample_output.csv")
    parser.add_argument("--limit", type=int, default=0, help="Optional cap on number of cases to process")
    parser.add_argument("--workers", type=int, default=3, help="Concurrent worker threads for Gemini synthesis")
    parser.add_argument("--batch-size", type=int, default=8, help="Number of cases synthesized per Gemini API call")
    parser.add_argument("--rpm", type=float, default=14.0, help="Max Gemini requests per minute across workers")
    parser.add_argument("--model", type=str, default=DEFAULT_MODEL, help="Gemini model ID for case synthesis")
    parser.add_argument("--media-model", type=str, default=DEFAULT_MEDIA_MODEL, help="Gemini model ID for cached media inspection")
    parser.add_argument("--precache-media", action="store_true", help="Pre-inspect unique uncached creative media and exit")
    parser.add_argument("--resume", action="store_true", help="Reuse already-succeeded case traces from traces/")
    parser.add_argument("--no-llm", action="store_true", help="Run deterministic engine only (0 model calls)")
    args = parser.parse_args()

    t0 = time.time()
    store = DatasetStore(args.dataset)
    req_file = "sample_marketing_requests.csv" if args.sample else "marketing_requests.csv"
    reqs = store.load_requests(req_file)
    if args.limit > 0:
        reqs = reqs[: args.limit]

    out_csv = args.output or (REPO_ROOT / ("sample_run_output.csv" if args.sample else "output.csv"))
    traces_dir = CODE_DIR / ("sample_traces" if args.sample else "traces")
    eval_dir = CODE_DIR / "evaluation"
    cache_path = CODE_DIR / "cache" / "media_cache.json"

    tracker = UsageTracker()
    text_client = GeminiClient(model=args.model, tracker=tracker, rpm=args.rpm)
    media_client = GeminiClient(model=args.media_model, tracker=tracker, rpm=args.rpm)
    use_llm = (not args.no_llm) and text_client.enabled
    inspector = CreativeInspector(args.dataset, cache_path, media_client)

    if args.precache_media:
        _precache_needed_media(store, reqs, inspector, workers=args.workers)
        return

    print(
        f"[Proof & Pace] Running {len(reqs)} case(s) from {req_file} | "
        f"LLM={'enabled (' + args.model + ' + media:' + args.media_model + ')' if use_llm else 'disabled (deterministic)'} | "
        f"batch={args.batch_size} workers={args.workers} rpm={args.rpm}",
        flush=True,
    )

    results_by_idx: Dict[int, Dict[str, Any]] = {}
    pending_indices: List[int] = []
    for idx, req in enumerate(reqs):
        if args.resume:
            resumed = _load_resumed_trace(traces_dir, req["case_id"])
            if resumed is not None:
                results_by_idx[idx] = resumed
                continue
        pending_indices.append(idx)

    if args.resume and len(results_by_idx) > 0:
        print(f"  resumed {len(results_by_idx)} already-succeeded trace(s); running {len(pending_indices)} remaining", flush=True)

    # Chunk pending indices into batches for high token/RPM efficiency
    bs = max(1, int(args.batch_size))
    batches: List[List[int]] = [
        pending_indices[i : i + bs] for i in range(0, len(pending_indices), bs)
    ]

    def _exec_batch(idx_list: List[int]) -> List[tuple[int, Dict[str, Any]]]:
        if len(idx_list) == 1 or not use_llm:
            return [
                (
                    i,
                    run_case_agent(
                        store, reqs[i], client=text_client, inspector=inspector, use_llm=use_llm, traces_dir=traces_dir
                    ),
                )
                for i in idx_list
            ]
        batch_reqs = [reqs[i] for i in idx_list]
        batch_outs = run_batch_agent(
            store, batch_reqs, client=text_client, inspector=inspector, use_llm=use_llm, traces_dir=traces_dir
        )
        return list(zip(idx_list, batch_outs))

    if args.workers <= 1 or not use_llm:
        for b_idx, batch in enumerate(batches, start=1):
            for i, out in _exec_batch(batch):
                results_by_idx[i] = out
            print(f"  completed {len(results_by_idx)}/{len(reqs)} ({time.time() - t0:.1f}s)", flush=True)
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            futs = [pool.submit(_exec_batch, b) for b in batches]
            for fut in concurrent.futures.as_completed(futs):
                for i, out in fut.result():
                    results_by_idx[i] = out
                print(f"  completed {len(results_by_idx)}/{len(reqs)} ({time.time() - t0:.1f}s)", flush=True)

    ordered_rows = [results_by_idx[i]["row"] for i in range(len(reqs))]
    write_output_csv(ordered_rows, out_csv)
    print(f"[Proof & Pace] Wrote {len(ordered_rows)} rows to {out_csv}", flush=True)

    # Run full-run evaluator
    eval_res = evaluate_output_csv(store, req_file, out_csv, traces_dir=traces_dir)
    eval_md = eval_dir / ("sample_evaluation.md" if args.sample else "evaluation.md")
    usage_md = eval_dir / ("sample_usage_report.md" if args.sample else "usage_report.md")
    write_evaluation_markdown(eval_res, eval_md)
    usage_summary = _aggregate_full_run_usage(store, results_by_idx, inspector, len(reqs))
    write_usage_report_markdown(usage_summary, usage_md)

    print(
        f"[Evaluator] {eval_res['pass']} PASS · {eval_res['warn']} WARN · {eval_res['fail']} FAIL -> {eval_md}",
        flush=True,
    )
    print(
        f"[Usage] calls={usage_summary['total_calls']} total_tokens={usage_summary['total_tokens']:,} "
        f"avg_tokens/req={usage_summary['avg_tokens_per_request']:.1f} "
        f"est_cost=${usage_summary['estimated_total_cost_usd']:.4f} -> {usage_md}",
        flush=True,
    )

    if args.sample and args.limit == 0:
        bench = benchmark_against_sample(out_csv, args.dataset / "sample_output.csv")
        print(f"[Sample Benchmark vs sample_output.csv] {json.dumps(bench)}", flush=True)


if __name__ == "__main__":
    main()
