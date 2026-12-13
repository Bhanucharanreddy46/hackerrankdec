# Proof & Pace

**Make every next dollar earn its place.** Proof & Pace is a local, evidence-first campaign planning agent and budget review studio. It recommends eligible ad and scope allocations against the client’s qualifying outcome while enforcing the secondary metric limit. Unsupported rollout funds stay unallocated with the reason and evidence needed to revisit the decision.

## Run the agent

Keep the released `dataset/` directory at the checkout root, then run:

```bash
python3 code/main.py
```

This writes `output.csv`, one retrieval and verification trace per request to `code/evaluation/scored_agent_traces.jsonl`, and the full-run token/cost report to `code/evaluation/usage_report.md`. The batch engine is deterministic Python with no runtime model calls or credentials.

## Open the local review studio

```bash
python3 code/webapp.py
```

Open `http://127.0.0.1:8000`. The dashboard summarizes the portfolio, held budget, objective mix, and review queue. The campaign explorer provides plan, creative/tests, and evidence views, case recalculation, and JSON export. “What would change this plan?” turns held budget into case-level steps for pending reports, guardrail failures, creative clearance, requested outcome minimums, or approved capacity.

Use the `http://` address above rather than opening `code/web/index.html` directly; the page uses same-origin `/api/...` requests to the Python server. A directly opened file now redirects to the local server when it is running.

The campaign batch planner is deterministic and makes no model calls. The optional Workroom cloud mode uses the OpenAI Agents API. The key is read locally from `OPENAI_API_KEY` or a local env file and is never returned by the web app. Keep the app bound to localhost when a key is configured.

Portfolio alerts and Campaigns rows include **Analyze in AI Workroom**. The action opens `/workroom` with the selected case name, client goal, budget, guardrail, cutoff, and a downloadable JSON evidence attachment containing case scopes, campaign creatives, cutoff-filtered delivery and outcome reports, secondary reports, ad limits, completed comparison assignments, and video segment metrics. Prefilling stays local; creating a task or sending data to the AI agent remains an explicit user action. The AI Workroom sidebar badge updates with the count of tasks whose latest agent run is queued, running, cancelling, or completed. After submission, an animated preparation state leads to a task-specific `/workroom/<work_id>` route; refreshing that route reopens the task, its local snapshot, and any live AI run timeline.

The **AI Workroom** is one agent-led task surface. New work can start with the AI agent or a local profile. The compact Workroom shows task pills and run status above the active task, and its empty state previews an evidence table, guardrail check, and next action. The Q2 sample task and `campaign_performance_may2026.csv` are preloaded as synthetic data, with an in-page preview and CSV download. Selected local files appear as removable chips with byte size and row/character counts; inline warnings enforce the per-file and attachment-count limits. The create button follows the selected mode, requires a task name and prompt, and only enables AI after explicit data-transfer confirmation. The sample can be analyzed in Local profile without leaving the device; AI mode still asks for per-run confirmation before sending notes and attachments to OpenAI. Each item keeps its task thread, live run phases, streamed answer, stoppable runs, and local data snapshot together. Add a follow-up and choose whether to continue the agent; the app records the new turn and starts the next run. A separate run form lets you check exactly which saved files to include. The agent receives the item’s notes plus the selected CSV/JSON/TXT/Markdown attachments. API usage is billed to your OpenAI project.

Work items and agent answers stay under the repository-local `local_workspaces/` directory and are excluded from version control. Intake attachments are limited to 1 MB each. Cloud runs allow up to 50 selected files, 5 MiB per file, and 10 MiB total. The app streams progress, checks completed/failed/cancelled outcomes, offers a stop control, and deletes the remote session after the answer when possible. The Workroom does not infer client eligibility, causal lift, or authorized spend from user uploads.

The Guardrail Radar shows an advisory two-sided 95% Wilson interval for settled secondary rates; it does not replace the client’s limit or make causal claims.

## Architecture

- `code/tools/campaign_tools.py` — Read-only brief, scope, delivery, funnel, outcome, secondary metric, A/B, creative, and constraint retrieval with strict `as_of` filtering.
- `code/tools/creative_index.py` and `code/cache/creative_index.json` — Pre-indexed descriptions for the supplied media, language checks, playback-window matching, and creative/placement compliance.
- `code/planner/strategy.py` — Objective-aware allocation, signed caps, incomplete reporting, cohort bounds, completed comparisons, and proposed test costs/timing.
- `code/verifier/guardrails.py` — Deterministic budget, eligibility, cap, creative, secondary proof, and provenance checks with bounded repair.
- `code/workbench.py` — Local multi-turn work-item storage, CSV/JSON profiling, descriptive campaign metrics, explicit cutoff filtering, and evidence-gap guidance for user-supplied files.
- `code/workbench_agent.py` — Explicitly confirmed, background OpenAI Agents API runs, selected-file transfer, live progress, cancellation, locally saved final responses, and best-effort remote session cleanup.
- `code/evaluation/main.py` — Scored and prototype evaluator; writes one verdict per scored case.

## Evaluate

```bash
python3 code/evaluation/main.py
```

The evaluator audits the 500 scored plans and the 37 worked examples, including JSON shape, scope and campaign ownership, spend caps, secondary limits, budget math, cutoff provenance, tests, completed A/B arms, and per-case tool traces. See `evaluation/evaluation.md` for verdicts and `evaluation/usage_report.md` for the run’s token and cost report.

## Research notes and limits

Test recommendations favor a controlled comparison with one planned change, a stated qualifying outcome, and a pre-set rule for switching budget. Platform attribution is not presented as causal lift; use randomized holdout or incrementality methods when the question is whether advertising caused additional outcomes. Wilson intervals are a caution signal for proportion uncertainty and assume reported counts behave like independent trials.

- [Google Ads experiment principles](https://services.google.com/fh/files/misc/fundamental_principles_of_experimentation.pdf)
- [Meta incrementality measurement](https://www.facebook.com/business/measurement/incrementality)
- [NIST Wilson interval guidance](https://www.itl.nist.gov/div898/handbook/prc/section2/prc241.htm)
- [USPTO trademark search guidance](https://www.uspto.gov/trademarks/search/federal-trademark-searching)
- [Microsoft Design: UX design for agents](https://microsoft.design/articles/ux-design-for-agents/) — transparency, user control, and privacy patterns for agent interfaces.
- [OpenAI Agents API: events and items](https://developers.openai.com/api/docs/guides/agents-api/sessions/events) — live progress, output deltas, completion/failure handling, and cancellation.

Proof & Pace is the prototype name. A quick public search did not surface an exact match in this category. I rejected PlanProof because that name is already used for a [media-plan assessment product](https://mediaprooflabs.com/products). This is preliminary naming research, not trademark, company-name, or domain clearance. The mark is `code/web/logo.svg`.
