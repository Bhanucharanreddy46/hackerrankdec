"""Zero-dependency Gemini API REST client with retry, JSON mode, and exact token accounting."""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
DEFAULT_MEDIA_MODEL = os.environ.get("GEMINI_MEDIA_MODEL", "gemini-3.5-flash-lite")

# Approximate published standard-tier pricing per 1M tokens (USD) for usage_report.md estimation.
# Users can override via GEMINI_INPUT_PRICE_PER_M / GEMINI_OUTPUT_PRICE_PER_M env vars.
MODEL_PRICING_PER_1M: Dict[str, Tuple[float, float]] = {
    "gemini-4-hydrogen": (0.30, 2.50),
    "gemini-3.5-flash-lite": (0.10, 0.40),
    "gemini-4-neon": (1.25, 10.00),
}


class UsageTracker:
    """Thread-safe accumulator for per-model calls, tokens, and estimated USD cost."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.by_model: Dict[str, Dict[str, Any]] = {}

    def record(
        self,
        model: str,
        prompt_tokens: int,
        output_tokens: int,
        thought_tokens: int = 0,
        purpose: str = "agent",
    ) -> None:
        with self._lock:
            entry = self.by_model.setdefault(
                model,
                {
                    "provider": "Google Gemini API",
                    "model": model,
                    "calls": 0,
                    "input_tokens": 0,
                    "output_tokens": 0,
                    "thought_tokens": 0,
                    "by_purpose": {},
                },
            )
            entry["calls"] += 1
            entry["input_tokens"] += int(prompt_tokens)
            entry["output_tokens"] += int(output_tokens)
            entry["thought_tokens"] += int(thought_tokens)
            p = entry["by_purpose"].setdefault(purpose, {"calls": 0, "input_tokens": 0, "output_tokens": 0})
            p["calls"] += 1
            p["input_tokens"] += int(prompt_tokens)
            p["output_tokens"] += int(output_tokens)

    def _pricing(self, model: str) -> Tuple[float, float]:
        env_in = os.environ.get("GEMINI_INPUT_PRICE_PER_M")
        env_out = os.environ.get("GEMINI_OUTPUT_PRICE_PER_M")
        if env_in and env_out:
            return float(env_in), float(env_out)
        return MODEL_PRICING_PER_1M.get(model, (0.10, 0.40))

    def summary(self, num_requests: int) -> Dict[str, Any]:
        with self._lock:
            models_out = []
            tot_calls = 0
            tot_in = 0
            tot_out = 0
            tot_thought = 0
            tot_cost = 0.0
            for m, data in sorted(self.by_model.items()):
                pin, pout = self._pricing(m)
                billable_out = data["output_tokens"] + data["thought_tokens"]
                cost = (data["input_tokens"] / 1_000_000.0) * pin + (billable_out / 1_000_000.0) * pout
                tot_calls += data["calls"]
                tot_in += data["input_tokens"]
                tot_out += data["output_tokens"]
                tot_thought += data["thought_tokens"]
                tot_cost += cost
                models_out.append({
                    **data,
                    "billable_output_tokens": billable_out,
                    "total_tokens": data["input_tokens"] + billable_out,
                    "input_price_per_1m_usd": pin,
                    "output_price_per_1m_usd": pout,
                    "estimated_cost_usd": round(cost, 6),
                })

            denom = max(1, int(num_requests))
            grand_tokens = tot_in + tot_out + tot_thought
            return {
                "num_requests": int(num_requests),
                "models": models_out,
                "total_calls": tot_calls,
                "total_input_tokens": tot_in,
                "total_output_tokens": tot_out,
                "total_thought_tokens": tot_thought,
                "total_tokens": grand_tokens,
                "avg_tokens_per_request": round(grand_tokens / denom, 2),
                "estimated_total_cost_usd": round(tot_cost, 6),
                "estimated_cost_per_request_usd": round(tot_cost / denom, 6),
            }


class GeminiClient:
    """Minimal resilient Gemini REST client using Python's standard library."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: str = DEFAULT_MODEL,
        tracker: Optional[UsageTracker] = None,
        rpm: float = 14.0,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.environ.get("GEMINI_API_KEY", "")
        self.model = model
        self.tracker = tracker or UsageTracker()
        self._min_interval = (60.0 / rpm) if rpm and rpm > 0 else 0.0
        self._rate_lock = threading.Lock()
        self._next_allowed_ts = 0.0

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    def _wait_rate_slot(self) -> None:
        if self._min_interval <= 0:
            return
        with self._rate_lock:
            now = time.monotonic()
            wait = self._next_allowed_ts - now
            if wait > 0:
                self._next_allowed_ts += self._min_interval
            else:
                self._next_allowed_ts = now + self._min_interval
        if wait > 0:
            time.sleep(wait)

    def generate_json(
        self,
        prompt: str,
        system_instruction: Optional[str] = None,
        media_path: Optional[Path] = None,
        purpose: str = "agent",
        max_retries: int = 5,
        timeout: int = 60,
    ) -> Tuple[Optional[Dict[str, Any]], Dict[str, Any]]:
        """Call Gemini generateContent expecting JSON output; returns (parsed_json, meta)."""
        if not self.api_key:
            return None, {"skipped": True, "reason": "GEMINI_API_KEY not set"}

        parts: List[Dict[str, Any]] = []
        if media_path is not None and media_path.is_file():
            raw = media_path.read_bytes()
            mime, _ = mimetypes.guess_type(str(media_path))
            if not mime:
                mime = "video/mp4" if media_path.suffix.lower() == ".mp4" else "image/jpeg"
            parts.append({
                "inline_data": {
                    "mime_type": mime,
                    "data": base64.b64encode(raw).decode("ascii"),
                }
            })
        parts.append({"text": prompt})

        gen_cfg: Dict[str, Any] = {
            "responseMimeType": "application/json",
            "temperature": 0.0,
        }
        body: Dict[str, Any] = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": gen_cfg,
        }
        if system_instruction:
            body["systemInstruction"] = {"parts": [{"text": system_instruction}]}

        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={self.api_key}"
        )
        encoded = json.dumps(body).encode("utf-8")

        last_err = ""
        for attempt in range(max_retries):
            self._wait_rate_slot()
            req = urllib.request.Request(
                url,
                data=encoded,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                usage = data.get("usageMetadata", {})
                in_tok = int(usage.get("promptTokenCount", 0))
                out_tok = int(usage.get("candidatesTokenCount", 0))
                th_tok = int(usage.get("thoughtsTokenCount", 0))
                self.tracker.record(self.model, in_tok, out_tok, th_tok, purpose=purpose)

                candidates = data.get("candidates") or []
                text = ""
                if candidates:
                    cparts = candidates[0].get("content", {}).get("parts", [])
                    text = "".join(p.get("text", "") for p in cparts if isinstance(p, dict))
                parsed = _safe_parse_json(text)
                return parsed, {
                    "model": self.model,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                    "thought_tokens": th_tok,
                    "ok": parsed is not None,
                }
            except urllib.error.HTTPError as exc:
                err_body = ""
                try:
                    err_body = exc.read().decode("utf-8", errors="replace")
                except Exception:
                    pass
                last_err = f"HTTP {exc.code}: {err_body[:300]}"
                if exc.code == 429 and ("PerDay" in err_body or "GenerateRequestsPerDay" in err_body):
                    break
                if exc.code in (429, 500, 502, 503, 504) and attempt < max_retries - 1:
                    delay = _extract_retry_delay(err_body) or min(25.0, 2.0 * (2 ** attempt))
                    time.sleep(delay)
                    continue
                break
            except Exception as exc:
                last_err = str(exc)
                if attempt < max_retries - 1:
                    time.sleep(2.0 * (2 ** attempt))
                    continue
                break

        return None, {"model": self.model, "ok": False, "error": last_err}


def _extract_retry_delay(err_body: str) -> Optional[float]:
    import re
    m = re.search(r'"retryDelay"\s*:\s*"([0-9]+(?:\.[0-9]+)?)s"', err_body)
    if m:
        return min(65.0, float(m.group(1)) + 1.0)
    m2 = re.search(r"retry in\s+([0-9]+(?:\.[0-9]+)?)s", err_body, re.I)
    if m2:
        return min(65.0, float(m2.group(1)) + 1.0)
    return None


def _safe_parse_json(text: str) -> Optional[Dict[str, Any]]:
    s = (text or "").strip()
    if not s:
        return None
    if s.startswith("```"):
        s = s.strip("`")
        if s.lower().startswith("json"):
            s = s[4:].strip()
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except json.JSONDecodeError:
        start = s.find("{")
        end = s.rfind("}")
        if start != -1 and end > start:
            try:
                obj = json.loads(s[start : end + 1])
                return obj if isinstance(obj, dict) else None
            except json.JSONDecodeError:
                return None
        return None
