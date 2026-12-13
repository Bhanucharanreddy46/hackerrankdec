"""Local, deterministic work-item intake and tabular marketing analysis."""
from __future__ import annotations

import csv
import io
import json
import math
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

WORK_DIR = Path(__file__).resolve().parents[1] / "local_workspaces"
MAX_FILE_BYTES = 1_000_000
MAX_TURN_BYTES = 4_000_000
MAX_WORKSPACE_BYTES = 12_000_000
MAX_FILES_PER_TURN = 5
MAX_ROWS = 20_000
ALLOWED_EXTENSIONS = {".csv", ".json", ".txt", ".md"}
_LOCK = threading.RLock()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_id(work_id: str) -> str:
    if not re.fullmatch(r"work_[0-9a-f]{12}", str(work_id or "")):
        raise ValueError("Invalid work item ID")
    return work_id


def _clean_text(value: Any, limit: int, label: str, required: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text")
    value = value.strip()
    if len(value) > limit:
        raise ValueError(f"{label} is too long (maximum {limit:,} characters)")
    if required and not value:
        raise ValueError(f"{label} is required")
    return value


def _clean_files(value: Any) -> list[dict[str, str]]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > MAX_FILES_PER_TURN:
        raise ValueError(f"Attach up to {MAX_FILES_PER_TURN} files per update")
    cleaned: list[dict[str, str]] = []
    total = 0
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Each attachment must include a filename and text content")
        raw_name = str(item.get("name") or "attachment.txt").replace("\\", "/").split("/")[-1]
        name = re.sub(r"[^A-Za-z0-9._ -]", "_", raw_name).strip(" .")[:120] or "attachment.txt"
        ext = Path(name).suffix.lower()
        if ext not in ALLOWED_EXTENSIONS:
            raise ValueError(f"Unsupported file type for {name}; use CSV, JSON, TXT, or Markdown")
        content = item.get("content")
        if not isinstance(content, str):
            raise ValueError(f"{name} must be uploaded as readable text")
        if "\x00" in content:
            raise ValueError(f"{name} contains binary data; upload a text or CSV export")
        size = len(content.encode("utf-8"))
        if size > MAX_FILE_BYTES:
            raise ValueError(f"{name} is larger than 1 MB")
        total += size
        cleaned.append({"name": name, "content": content})
    if total > MAX_TURN_BYTES:
        raise ValueError("Attachments in this update exceed 4 MB total")
    return cleaned


def _path(work_id: str) -> Path:
    return WORK_DIR / (_safe_id(work_id) + ".json")


def _read(work_id: str) -> dict[str, Any] | None:
    path = _path(work_id)
    if not path.is_file():
        return None
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def _write(work: dict[str, Any]) -> None:
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    path = _path(work["work_id"])
    temp = path.with_suffix(".tmp")
    with temp.open("w", encoding="utf-8", newline="\n") as f:
        json.dump(work, f, ensure_ascii=False, separators=(",", ":"))
        f.write("\n")
    temp.replace(path)


def _public(work: dict[str, Any], include_ai_runs: bool = True) -> dict[str, Any]:
    turns = []
    for turn_index, turn in enumerate(work.get("turns", [])):
        turns.append(
            {
                "created_at": turn.get("created_at"),
                "message": turn.get("message", ""),
                "context": turn.get("context", ""),
                "files": [
                    {
                        "name": f["name"],
                        "size_bytes": len(f.get("content", "").encode("utf-8")),
                        "turn_index": turn_index,
                        "file_index": file_index,
                    }
                    for file_index, f in enumerate(turn.get("files", []))
                ],
            }
        )
    return {
        "work_id": work["work_id"],
        "title": work["title"],
        "created_at": work["created_at"],
        "updated_at": work["updated_at"],
        "turns": turns,
        "analysis": work.get("analysis"),
        "analysis_count": len(work.get("analyses", [])),
        "ai_runs": [
            {key: value for key, value in run.items() if key not in {"session_id", "cancel_requested"}}
            for run in work.get("ai_runs", [])
        ] if include_ai_runs else [],
    }


def list_workspaces() -> list[dict[str, Any]]:
    with _LOCK:
        if not WORK_DIR.exists():
            return []
        items = []
        for path in WORK_DIR.glob("work_*.json"):
            try:
                work = json.loads(path.read_text(encoding="utf-8"))
                public = _public(work, include_ai_runs=False)
                public["preview"] = (work.get("turns") or [{}])[0].get("message", "")[:180]
                public["file_count"] = sum(len(t.get("files", [])) for t in work.get("turns", []))
                latest_run = (work.get("ai_runs") or [{}])[-1]
                public["agent_status"] = latest_run.get("status")
                public["agent_progress"] = latest_run.get("progress")
                items.append(public)
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return sorted(items, key=lambda x: x.get("updated_at", ""), reverse=True)


def get_workspace(work_id: str) -> dict[str, Any] | None:
    with _LOCK:
        work = _read(work_id)
        return _public(work) if work else None


def delete_workspace(work_id: str) -> bool:
    with _LOCK:
        path = _path(work_id)
        if path.is_file():
            path.unlink()
            return True
        return False


def create_workspace(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Request body must be an object")
    title = _clean_text(payload.get("title"), 120, "Title")
    message = _clean_text(payload.get("message"), 5000, "Work request", required=True)
    context = _clean_text(payload.get("context"), 8000, "Additional context")
    files = _clean_files(payload.get("files"))
    if not title:
        title = message.splitlines()[0][:90].strip() or "Untitled work"
    work_id = "work_" + uuid.uuid4().hex[:12]
    work = {
        "work_id": work_id,
        "title": title,
        "created_at": _now(),
        "updated_at": _now(),
        "turns": [{"created_at": _now(), "message": message, "context": context, "files": files}],
        "analyses": [],
    }
    work["analysis"] = analyze_workspace(work)
    work["analyses"].append(work["analysis"])
    with _LOCK:
        _write(work)
        return _public(work)


def add_follow_up(work_id: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        raise ValueError("Request body must be an object")
    message = _clean_text(payload.get("message"), 5000, "Follow-up", required=True)
    context = _clean_text(payload.get("context"), 8000, "Additional context")
    files = _clean_files(payload.get("files"))
    with _LOCK:
        work = _read(work_id)
        if not work:
            return None
        total = sum(
            len(f.get("content", "").encode("utf-8"))
            for t in work.get("turns", [])
            for f in t.get("files", [])
        ) + sum(len(f["content"].encode("utf-8")) for f in files)
        if total > MAX_WORKSPACE_BYTES:
            raise ValueError("This work item has reached its 12 MB attachment limit")
        work.setdefault("turns", []).append(
            {"created_at": _now(), "message": message, "context": context, "files": files}
        )
        work["updated_at"] = _now()
        work["analysis"] = analyze_workspace(work)
        work.setdefault("analyses", []).append(work["analysis"])
        _write(work)
        return _public(work)


def _norm(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _number(value: Any) -> float | None:
    if value is None:
        return None
    s = str(value).strip().replace(",", "").replace("$", "").replace("₹", "").replace("€", "")
    if not s or s in {"-", "—", "n/a", "na", "null", "none"}:
        return None
    negative = s.startswith("(") and s.endswith(")")
    s = s.strip("()% ")
    try:
        n = float(s)
        if not math.isfinite(n):
            return None
        return -n if negative else n
    except ValueError:
        return None


def _find_col(headers: list[str], aliases: tuple[str, ...]) -> str | None:
    normalized = {_norm(h): h for h in headers}
    for alias in aliases:
        if _norm(alias) in normalized:
            return normalized[_norm(alias)]
    for h in headers:
        nh = _norm(h)
        if any(_norm(alias) in nh for alias in aliases if len(_norm(alias)) > 4):
            return h
    return None


def _table_from_file(file: dict[str, str]) -> tuple[list[str], list[dict[str, Any]], str | None, bool]:
    ext = Path(file["name"]).suffix.lower()
    content = file.get("content", "")
    if ext == ".csv":
        try:
            sample = content[:4096]
            try:
                dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
            except csv.Error:
                dialect = csv.excel
            reader = csv.DictReader(io.StringIO(content), dialect=dialect)
            headers = [str(h or "").strip() for h in (reader.fieldnames or [])]
            if not headers:
                return [], [], "CSV has no header row.", False
            rows = []
            capped = False
            for idx, row in enumerate(reader):
                if idx >= MAX_ROWS:
                    capped = True
                    break
                rows.append({h: (row.get(h) or "").strip() for h in headers})
            return headers, rows, None, capped
        except (csv.Error, UnicodeError) as exc:
            return [], [], f"Could not parse CSV: {exc}", False
    if ext == ".json":
        try:
            raw = json.loads(content)
        except json.JSONDecodeError as exc:
            return [], [], f"Invalid JSON: {exc.msg} at character {exc.pos}.", False
        records = raw if isinstance(raw, list) else None
        if isinstance(raw, dict):
            records = next(
                (v for v in raw.values() if isinstance(v, list) and (not v or all(isinstance(x, dict) for x in v))),
                None,
            )
            if records is None:
                records = [raw]
        if not isinstance(records, list):
            return [], [], "JSON needs to be an object or a list of objects to profile.", False
        rows = [x for x in records if isinstance(x, dict)][:MAX_ROWS]
        headers = sorted({str(k) for row in rows for k in row.keys()})
        return headers, [{h: row.get(h, "") for h in headers} for row in rows], None, len(records) > MAX_ROWS
    return [], [], None, False


def _limit_from_text(text: str) -> tuple[str, str, float] | None:
    labels = ("return rate", "returns", "uninstall rate", "refund rate", "rejection rate", "opt-out rate", "bounce rate")
    ops = r"(?:at or below|at most|no more than|less than or equal to|<=|≤|below|under)"
    for label in labels:
        m = re.search(rf"{re.escape(label)}[^\n,.;%]{{0,38}}?{ops}\s*(\d+(?:\.\d+)?)\s*%", text, re.I)
        if m:
            phrase = m.group(0).lower()
            strict = re.search(r"\b(?:below|under)\b", phrase) and "at or below" not in phrase
            return label, "<" if strict else "<=", float(m.group(1))
    return None


def _date_cutoff(text: str) -> str | None:
    m = re.search(r"\b(?:as[_ -]?of|cutoff|cut-off)\s*(?:date\s*)?[:=]?\s*(20\d{2}-\d{2}-\d{2})", text, re.I)
    return m.group(1) if m else None


def _profile(file: dict[str, str], task_text: str) -> dict[str, Any]:
    headers, rows, error, capped = _table_from_file(file)
    ext = Path(file["name"]).suffix.lower()
    size = len(file.get("content", "").encode("utf-8"))
    result: dict[str, Any] = {"name": file["name"], "type": ext[1:].upper(), "size_bytes": size}
    if ext in {".txt", ".md"}:
        result.update({"structured": False, "characters": len(file.get("content", "")), "note": "Text is retained as work context; upload a CSV or JSON table for computed performance metrics."})
        return result
    if error:
        result.update({"structured": False, "error": error, "rows": 0, "columns": headers})
        return result
    cutoff = _date_cutoff(task_text)
    date_cols = [h for h in headers if _norm(h) in {"date", "deliverydate", "reportdate", "reportedon", "publicationdate", "publishedon", "asof", "settleson"}]
    excluded = 0
    if cutoff and date_cols:
        kept = []
        for row in rows:
            dates = [str(row.get(c, ""))[:10] for c in date_cols if re.match(r"20\d{2}-\d{2}-\d{2}", str(row.get(c, "")))]
            if dates and any(d > cutoff for d in dates):
                excluded += 1
            else:
                kept.append(row)
        rows = kept
    missing = []
    for h in headers:
        count = sum(1 for row in rows if row.get(h) in (None, ""))
        if count:
            missing.append({"column": h, "count": count, "rate_pct": round(count * 100 / max(1, len(rows)), 1)})
    missing.sort(key=lambda x: (-x["count"], x["column"]))
    duplicate_rows = max(0, len(rows) - len({json.dumps(row, sort_keys=True, default=str) for row in rows}))
    spend_col = _find_col(headers, ("spend_usd", "spend", "media_cost", "cost_usd", "cost"))
    click_col = _find_col(headers, ("clicks", "link_clicks"))
    impression_col = _find_col(headers, ("impressions", "impression_count"))
    outcome_col = _find_col(headers, ("fulfilled_orders", "fulfilled_order_count", "qualified_downloads", "confirmed_outcomes", "qualifying_outcomes", "conversions", "orders", "purchases", "downloads", "leads", "outcomes"))
    revenue_col = _find_col(headers, ("revenue_usd", "revenue", "sales_value", "conversion_value"))
    returns_col = _find_col(headers, ("returns", "return_count", "returned_orders", "refunds"))
    return_rate_col = _find_col(headers, ("return_rate_pct", "return_rate", "returns_rate"))
    dims = []
    for aliases in (("ad_variant_id", "ad_id"), ("scope_id",), ("market", "country", "region"), ("placement", "platform"), ("campaign_id",)):
        col = _find_col(headers, aliases)
        if col and col not in dims:
            dims.append(col)
    dims = dims[:2]
    groups: dict[tuple[str, ...], list[dict[str, Any]]] = {}
    for row in rows:
        key = tuple(str(row.get(d, "") or "(blank)") for d in dims) if dims else ("All rows",)
        groups.setdefault(key, []).append(row)
    objective_text = task_text.lower()
    wants_low_cost = any(x in objective_text for x in ("cheaper", "lower cost", "lowest cost", "cost per", "cpa"))
    wants_roas = any(x in objective_text for x in ("roas", "revenue", "sales value", "return on ad spend"))
    wants_volume = any(x in objective_text for x in ("maximize", "maximise", "most outcomes", "more orders", "more downloads", "highest volume", "more conversions"))
    limit = _limit_from_text(task_text)
    aggregates = []
    for key, group in groups.items():
        def total(col: str | None) -> float | None:
            if not col:
                return None
            vals = [_number(row.get(col)) for row in group]
            vals = [x for x in vals if x is not None]
            return round(sum(vals), 4) if vals else None
        spend, clicks, impressions, outcomes, revenue, returns = map(total, (spend_col, click_col, impression_col, outcome_col, revenue_col, returns_col))
        cpa = round(spend / outcomes, 4) if spend is not None and outcomes and outcomes > 0 else None
        ctr = round(clicks * 100 / impressions, 4) if clicks is not None and impressions and impressions > 0 else None
        roas = round(revenue / spend, 4) if revenue is not None and spend and spend > 0 else None
        return_rate = round(returns * 100 / outcomes, 4) if returns is not None and outcomes and outcomes > 0 else None
        if return_rate is None and return_rate_col:
            vals = [_number(row.get(return_rate_col)) for row in group]
            vals = [x for x in vals if x is not None]
            if vals:
                avg = sum(vals) / len(vals)
                if avg <= 1 and "pct" not in _norm(return_rate_col):
                    avg *= 100
                return_rate = round(avg, 4)
        guardrail_pass = None
        if limit:
            metric_label = _norm(limit[0])
            if "return" in metric_label:
                guarded_value = return_rate
            elif "uninstall" in metric_label:
                col = _find_col(headers, ("uninstall_rate_pct", "uninstall_rate", "uninstalls"))
                vals = [_number(row.get(col)) for row in group] if col else []
                vals = [x for x in vals if x is not None]
                guarded_value = sum(vals) / len(vals) if vals else None
                if guarded_value is not None and guarded_value <= 1 and col and "pct" not in _norm(col): guarded_value *= 100
            else:
                col = _find_col(headers, (limit[0],))
                vals = [_number(row.get(col)) for row in group] if col else []
                vals = [x for x in vals if x is not None]
                guarded_value = sum(vals) / len(vals) if vals else None
            guardrail_pass = None if guarded_value is None else (guarded_value < limit[2] if limit[1] == "<" else guarded_value <= limit[2])
        aggregates.append({
            "group": " · ".join(key), "rows": len(group), "spend_usd": spend,
            "clicks": clicks, "impressions": impressions, "ctr_pct": ctr,
            "outcomes": outcomes, "cost_per_outcome_usd": cpa,
            "revenue_usd": revenue, "roas": roas, "returns": returns,
            "return_rate_pct": return_rate, "guardrail_pass": guardrail_pass,
        })
    if wants_low_cost and outcome_col and spend_col:
        aggregates.sort(key=lambda x: (x["cost_per_outcome_usd"] is None, x["cost_per_outcome_usd"] or math.inf))
        ranking = "lowest cost per observed outcome"
    elif wants_roas and revenue_col and spend_col:
        aggregates.sort(key=lambda x: (x["roas"] is None, -(x["roas"] or 0)))
        ranking = "highest observed return on ad spend"
    elif (wants_volume or outcome_col) and outcome_col:
        aggregates.sort(key=lambda x: (x["outcomes"] is None, -(x["outcomes"] or 0)))
        ranking = "most observed outcomes"
    elif click_col:
        aggregates.sort(key=lambda x: -(x["clicks"] or 0))
        ranking = "most observed clicks"
    else:
        ranking = "no outcome ranking available"
    ranked = [x for x in aggregates if not limit or x["guardrail_pass"] is True]
    cautions = []
    if capped:
        cautions.append(f"Only the first {MAX_ROWS:,} records were profiled.")
    if cutoff:
        if date_cols:
            cautions.append(f"Applied the requested {cutoff} cutoff to recognized date columns; excluded {excluded} post-cutoff rows.")
        else:
            cautions.append(f"The request names cutoff {cutoff}, but no recognized date column was found; no temporal filter was possible.")
    if duplicate_rows:
        cautions.append(f"Found {duplicate_rows} exact duplicate rows; aggregate totals include them until you confirm they are duplicates to remove.")
    if limit and all(x["guardrail_pass"] is None for x in aggregates):
        cautions.append(f"Could not verify the requested {limit[0]} limit from available columns; no placement was marked compliant.")
    if not spend_col:
        cautions.append("No spend/cost column was identified, so cost per outcome and budget efficiency cannot be calculated.")
    if any(_norm(h) in {"deliveryid", "reportid"} for h in headers):
        cautions.append("Delivery/report IDs are present, but this upload does not include the joined source definitions. Confirm the row grain and snapshot rules before summing outcomes; repeated snapshots could double-count.")
    if not outcome_col:
        cautions.append("No qualifying outcome column was identified. Clicks and engagement are not substitutes for the client’s business result.")
    if limit and not ranked:
        cautions.append("No group has a measurable passing value for the stated secondary limit; this analysis does not recommend funding a group.")
    # Keep rejected cohorts visible so a cheaper but guardrail-failing option is explainable.
    selected = aggregates[:5]
    result.update({
        "structured": True, "rows": len(rows), "columns": headers,
        "missing_columns": missing[:6], "duplicate_rows": duplicate_rows,
        "cutoff": cutoff, "excluded_post_cutoff_rows": excluded,
        "metrics_detected": {"spend": spend_col, "clicks": click_col, "impressions": impression_col, "outcome": outcome_col, "revenue": revenue_col, "returns": returns_col or return_rate_col},
        "ranking_basis": ranking, "secondary_limit": ({"metric": limit[0], "operator": limit[1], "limit_pct": limit[2]} if limit else None),
        "groups": selected, "group_count": len(aggregates), "cautions": cautions,
    })
    return result


def analyze_workspace(work: dict[str, Any]) -> dict[str, Any]:
    turns = work.get("turns", [])
    task_text = "\n".join(
        part for turn in turns for part in (turn.get("message", ""), turn.get("context", "")) if part
    )
    attachments = [f for turn in turns for f in turn.get("files", [])]
    profiles = [_profile(f, task_text) for f in attachments]
    structured = [x for x in profiles if x.get("structured")]
    total_rows = sum(x.get("rows", 0) for x in structured)
    findings = []
    next_steps = []
    if not attachments:
        findings.append("Work request saved. No supporting files have been attached yet.")
        next_steps.append("Attach a CSV or JSON export with delivery, spend, clicks, and the client’s qualifying outcome to calculate a placement comparison.")
    elif not structured:
        findings.append("The notes and instructions are saved as context, but no structured table was available for metric calculations.")
        next_steps.append("Add a CSV or JSON performance export; include an as-of/report date, the primary outcome, and any secondary-limit columns.")
    else:
        findings.append(f"Profiled {len(structured)} structured file(s) with {total_rows:,} rows in total. Each file is analyzed separately to avoid silently combining overlapping exports.")
        for profile in structured:
            if profile.get("groups"):
                first = profile["groups"][0]
                findings.append(f"{profile['name']}: top observed group by {profile['ranking_basis']} is {first['group']}.")
        next_steps.append("Confirm the uploaded outcome column is the client’s qualifying event and the date fields reflect the requested reporting cutoff.")
    has_budget = bool(re.search(r"(?:\bbudget\b|\bavailable to spend\b|\btotal allocation\b)[^\n.]{0,35}(?:\$?\s*\d[\d,.]*|\d+\s*(?:usd|dollars?))|\$\s*\d[\d,.]*[^\n.]{0,30}\b(?:budget|available|to spend)\b", task_text, re.I))
    has_limit = bool(_limit_from_text(task_text))
    if structured:
        if not has_limit:
            next_steps.append("Add the client’s secondary metric and numeric limit before treating any group as compliant.")
        if not has_budget:
            next_steps.append("Add the available client budget and any scope/ad caps before asking for an exact allocation.")
        next_steps.append("Use the per-file group table as a provisional evidence comparison; this local analyst does not infer eligibility, causality, or spend authorization from raw performance alone.")
    cautions = []
    for profile in profiles:
        cautions.extend(f"{profile['name']}: {x}" for x in profile.get("cautions", []))
        if profile.get("error"):
            cautions.append(f"{profile['name']}: {profile['error']}")
    if not cautions:
        cautions.append("Deterministic local analysis only: observed rates and rankings are descriptive, not proof of incremental lift or statistical significance.")
    return {
        "engine": "Proof & Pace local analyst",
        "created_at": _now(),
        "turn_count": len(turns),
        "input_file_count": len(attachments),
        "summary": f"Reviewed {len(turns)} work update(s) and {len(attachments)} attachment(s). {total_rows:,} structured rows were profiled locally.",
        "findings": findings,
        "files": profiles,
        "next_steps": list(dict.fromkeys(next_steps)),
        "cautions": list(dict.fromkeys(cautions)),
    }
