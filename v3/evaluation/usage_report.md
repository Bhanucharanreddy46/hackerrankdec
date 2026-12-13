# Full-run token usage and cost report

Run: `python3 code/main.py` against the 500 rows in `dataset/marketing_requests.csv`.

| Provider | Model | Calls | Input tokens | Output tokens | Total tokens | Estimated cost (USD) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| None (deterministic local Python + pre-indexed multimodal cache) | None | 0 | 0 | 0 | 0 | $0.00 |

- Requests processed: 500
- Average total tokens per request: 0
- Average estimated cost per request: $0.00
- Estimated full-run cost: $0.00
- Cached multimodal creative assets (`code/cache/creative_index.json`): 88
- Wall-clock execution time: 0.90s

Runtime token counts and model API costs are zero because the batch execution engine uses deterministic SQLite retrieval, pre-cached multimodal creative indexing (images + timestamped video scenes), and deterministic constraint optimization/verification.
