# Proof & Pace — Campaign Decision Agent & Evaluator

Solution for **HackerRank Orchestrate — December 2026 ("Are the Campaigns Working?")**.

## Architecture

1. **Deterministic SQLite Evidence & Allocation Engine (`code/evidence_engine.py`)**
   - Loads all 8 SQLite databases (`ads`, `case_scopes`, `ad_limits`, `delivery_report`, `outcome_reports`, `secondary_reports`, `ab_tests`, `video_segment_metrics`) and all 30 markdown campaign briefs (indexed by `campaign_id`).
   - Strictly enforces the `as_of` cutoff on every delivery, outcome report, secondary report, ad limit (`effective_on <= as_of`), completed A/B test (`reported_on <= as_of`), and video segment report so future data never leaks into decisions.
   - Computes exact primary metrics (`cost_per_outcome`, `net_value` incorporating `outcome_value_usd` / signed per-ad contribution terms from `ad_limits` or request text minus `incentive_cost_usd`, and `max_confirmed_outcomes`) and secondary limit compliance (`<=` / `>=`; `confirmed` / `pending` / `unavailable`).
   - Runs a greedy optimal marginal-efficiency budget allocator across eligible, limit-compliant placements respecting `budget_usd`, `case_scopes.max_spend_usd`, `ad_limits.max_spend_usd`, and `remaining_capacity`.

2. **Cached Multimodal Creative Inspector (`code/creative_inspector.py`)**
   - Inspects referenced campaign and peer images (`.jpg`) and videos (`.mp4`) under `dataset/media/` via Gemini (`gemini-3.5-flash-lite`), deduplicated by `media_path` and cached in `code/cache/media_cache.json` so each unique media asset is inspected at most once across all 500 requests.

3. **Hybrid Strategist, Placement-Approval Tie Resolver & Comparison Synthesizer (`code/agent.py`)**
   - Synthesizes creative recommendations (citing exact video timestamps, copy quotes, or inspected visual elements), completed A/B test findings, controlled follow-up A/B test proposals (with deterministic budget reconciliation for `estimated_cost_usd`, `available_for_test_usd`, and `fits_budget`), grounded citations, and question-specific rationale in efficient batches (`--batch-size 10`) with single-case retry fallback.
   - On exact-tie placement-approval cases where two fundable ads share identical primary metrics, inspects the full campaign brief, ad copy/CTA, and cached visual/video inspections to identify the placement-approved ad(s) and deterministically reallocates budget strictly to approved creative(s), leaving any capped excess in `unallocated_budget_usd`.
   - Writes one structured agent trace per scored request to `code/traces/<case_id>.json`.

4. **Full-Run Evaluator (`code/evaluator.py`)**
   - Independently recomputes cutoff-safe SQLite ground truth and audits every row of `output.csv` across **Evidence**, **Reasoning**, and **Decision** rubrics, writing `evaluation/evaluation.md` (one verdict per scored `case_id`) and `evaluation/usage_report.md` (per-model calls, input/output/thinking tokens, averages per request, and estimated USD cost).

## Setup & Reproduction

Requires **Python 3.10+** (standard library only; no third-party `pip install` packages required; see `requirements.txt`).

Place the supplied `dataset/` directory beside `code/` (at the repository root), export your Gemini API key, and run one command to reproduce `output.csv`, all 500 scored traces, `evaluation/evaluation.md`, and `evaluation/usage_report.md`:

```bash
export GEMINI_API_KEY="your-gemini-api-key"

# Single command to reproduce output.csv + traces + evaluation & usage reports
python3 code/main.py --batch-size 10 --workers 3 --rpm 20 --resume
```

Optional flags:
- `--precache-media`: Pre-inspect all unique uncached creative media assets into `code/cache/media_cache.json` before synthesis.
- `--sample`: Run the 37 worked sample cases and print exact-match parity against `dataset/sample_output.csv`.
- `--dataset /path/to/dataset --output /path/to/output.csv`: Override input dataset or output CSV paths.

## Comparisons, Evaluation & Reproducibility

- **How comparisons are used:** Completed A/B tests with `reported_on <= as_of` are retrieved from `ab_tests.sqlite`, pooled per arm across linked deliveries, evaluated against the request's primary metric and secondary limit, and emitted as `"status": "analyzed"` entries in `comparisons_json`. When a request asks for a follow-up experiment, the agent drafts controlled `"status": "proposed"` arms with `available_for_test_usd` and `fits_budget` deterministically reconciled against `unallocated_budget_usd` (and `fits_deadline` included only when a test deadline is explicitly asked).
- **How the evaluator reviews decisions:** Every scored case is checked for exact 8-column CSV contract, 100% case coverage, campaign brief & `as_of` evidence grounding, exact primary/secondary metric and `meets_limit` parity, full coverage of completed A/B tests, proposed test budget arithmetic, placement eligibility, scope and effective `ad_limits` caps, and exact budget reconciliation (`sum(allocations) + unallocated_budget_usd == budget_usd`). The submitted 500-case run achieved **500 PASS · 0 WARN · 0 FAIL**.
- **Model cost & nondeterminism:** All non-tied allocations, unallocated budgets, and decision metrics are 100% deterministic from SQLite. Multimodal creative inspection and narrative synthesis use `gemini-3.5-flash-lite` at `temperature=0.0` (with 3 early sample-cached media inspections from `gemini-4-hydrogen`). Full 500-case run totals: **139 model calls**, **1,447,134 total tokens** (~2,894 tokens/request), and **$0.1928 estimated total USD cost** (~$0.000386/request). Minor phrasing differences in prose rationales or creative recommendations can occur across LLM API runs due to backend floating-point nondeterminism, while numerical metrics, spend caps, and budget totals remain invariant.
