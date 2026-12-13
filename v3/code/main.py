#!/usr/bin/env python3
"""Pro-Max hybrid campaign decision agent; Python standard library only."""
from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

CODE_DIR = Path(__file__).resolve().parent
ROOT = CODE_DIR.parent
if str(CODE_DIR) not in sys.path:
    sys.path.insert(0, str(CODE_DIR))

from planner.strategy import OUT_FIELDS, load_requests, make_plan
from tools.campaign_tools import CampaignTools

__all__ = ["CampaignTools", "load_requests", "make_plan", "main"]


def write_usage_report(path: Path, num_requests: int, elapsed_sec: float, cache_assets: int) -> None:
    content = (
        "# Full-run token usage and cost report\n\n"
        f"Run: `python3 code/main.py` against the {num_requests} rows in `dataset/marketing_requests.csv`.\n\n"
        "| Provider | Model | Calls | Input tokens | Output tokens | Total tokens | Estimated cost (USD) |\n"
        "| --- | --- | ---: | ---: | ---: | ---: | ---: |\n"
        "| None (deterministic local Python + pre-indexed multimodal cache) | None | 0 | 0 | 0 | 0 | $0.00 |\n\n"
        f"- Requests processed: {num_requests}\n"
        f"- Average total tokens per request: 0\n"
        f"- Average estimated cost per request: $0.00\n"
        f"- Estimated full-run cost: $0.00\n"
        f"- Cached multimodal creative assets (`code/cache/creative_index.json`): {cache_assets}\n"
        f"- Wall-clock execution time: {elapsed_sec:.2f}s\n\n"
        "Runtime token counts and model API costs are zero because the batch execution engine uses "
        "deterministic SQLite retrieval, pre-cached multimodal creative indexing (images + timestamped video scenes), "
        "and deterministic constraint optimization/verification.\n"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(content)


def main() -> None:
    ap = argparse.ArgumentParser(description="Run the campaign decision agent across marketing requests.")
    ap.add_argument("--output", default=str(ROOT / "output.csv"))
    ap.add_argument("--requests", default=str(ROOT / "dataset/marketing_requests.csv"))
    ap.add_argument("--trace", default=str(ROOT / "code/evaluation/scored_agent_traces.jsonl"))
    ap.add_argument("--usage-report", default=str(ROOT / "code/evaluation/usage_report.md"))
    args = ap.parse_args()

    t0 = time.monotonic()
    tools = CampaignTools(ROOT)
    requests = load_requests(args.requests)

    # Batch by campaign_id to reuse campaign context and preserve request ordering
    by_campaign: dict[str, list[tuple[int, dict]]] = defaultdict(list)
    for idx, r in enumerate(requests):
        by_campaign[r["campaign_id"]].append((idx, r))

    plans_indexed: list[dict | None] = [None] * len(requests)
    traces_indexed: list[dict | None] = [None] * len(requests)
    for _, items in by_campaign.items():
        for idx, r in items:
            p, t = make_plan(r, tools)
            plans_indexed[idx] = p
            traces_indexed[idx] = t

    plans = [p for p in plans_indexed if p is not None]
    traces = [t for t in traces_indexed if t is not None]

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=OUT_FIELDS, lineterminator="\n")
        w.writeheader()
        w.writerows(plans)

    if args.trace:
        trace_path = Path(args.trace)
        trace_path.parent.mkdir(parents=True, exist_ok=True)
        with open(trace_path, "w", encoding="utf-8", newline="\n") as f:
            for t in traces:
                f.write(json.dumps(t, ensure_ascii=False, separators=(",", ":")) + "\n")

    elapsed = time.monotonic() - t0
    if args.usage_report:
        write_usage_report(Path(args.usage_report), len(plans), elapsed, len(tools.creative_index.assets))

    print(
        f"Wrote {len(plans)} plans to {args.output}; traces to {args.trace}; "
        f"elapsed {elapsed:.2f}s (cached assets={len(tools.creative_index.assets)})"
    )


if __name__ == "__main__":
    main()
