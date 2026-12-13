"""Cached multimodal creative inspector for campaign and peer images/videos."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from gemini_client import GeminiClient


INSPECT_SYSTEM = (
    "You inspect advertising creative images and short videos for a marketing analytics agent. "
    "Describe strictly what is visibly shown or written on screen. Never invent timestamps or text."
)


class CreativeInspector:
    """Inspects dataset/media assets via Gemini and caches results per ad_id."""

    def __init__(self, dataset_dir: Path, cache_path: Path, client: GeminiClient) -> None:
        self.dataset_dir = dataset_dir
        self.cache_path = cache_path
        self.client = client
        self._lock = threading.Lock()
        self._cache: Dict[str, Dict[str, Any]] = {}
        self._by_path: Dict[str, Dict[str, Any]] = {}
        self._load_cache()

    def _load_cache(self) -> None:
        if self.cache_path.is_file():
            try:
                self._cache = json.loads(self.cache_path.read_text(encoding="utf-8"))
                for val in self._cache.values():
                    if isinstance(val, dict) and val.get("media_path"):
                        self._by_path[val["media_path"]] = val
            except Exception:
                self._cache = {}
                self._by_path = {}

    def _save_cache(self) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        self.cache_path.write_text(
            json.dumps(self._cache, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def get_by_media_path(self, media_rel: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            return self._by_path.get(media_rel)

    def inspect_ad(self, ad: Dict[str, Any], allow_llm: bool = True) -> Optional[Dict[str, Any]]:
        """Return cached or freshly inspected visual/video breakdown for an ad."""
        media_rel = (ad.get("media_path") or "").strip()
        if not media_rel:
            return None
        ad_id = ad["ad_id"]
        with self._lock:
            if ad_id in self._cache:
                return self._cache[ad_id]
            if media_rel in self._by_path:
                return self._by_path[media_rel]

        media_file = self.dataset_dir / media_rel
        if not media_file.is_file():
            alt = self.dataset_dir / "media" / Path(media_rel).name
            if alt.is_file():
                media_file = alt
            else:
                return None

        if not allow_llm or not self.client.enabled:
            return None

        is_video = media_file.suffix.lower() == ".mp4"
        if is_video:
            prompt = (
                f"Inspect this ad video for {ad.get('brand', '')} ({ad_id}). "
                f"Copy: {ad.get('ad_copy') or 'none'}. CTA: {ad.get('cta') or 'none'}.\n"
                "Return JSON with keys:\n"
                '- "media_type": "video"\n'
                '- "summary": concise 1-2 sentence description of visual flow\n'
                '- "scenes": array of {"timestamp": "MM:SS-MM:SS", "visual": "...", "on_screen_text": "..."}\n'
                '- "key_visual_elements": array of short strings (product shot, app UI, offer text, person, etc.)\n'
            )
        else:
            prompt = (
                f"Inspect this ad image for {ad.get('brand', '')} ({ad_id}). "
                f"Copy: {ad.get('ad_copy') or 'none'}. CTA: {ad.get('cta') or 'none'}.\n"
                "Return JSON with keys:\n"
                '- "media_type": "image"\n'
                '- "summary": concise 1-2 sentence description of the composition, focal object/person, and setting\n'
                '- "on_screen_text": exact text visible inside the image (or "")\n'
                '- "key_visual_elements": array of short strings\n'
            )

        parsed, meta = self.client.generate_json(
            prompt=prompt,
            system_instruction=INSPECT_SYSTEM,
            media_path=media_file,
            purpose="creative_inspection",
            timeout=90,
        )
        if parsed is None:
            return None

        result = {
            "ad_id": ad_id,
            "media_path": media_rel,
            **parsed,
            "_meta": meta,
        }
        with self._lock:
            self._cache[ad_id] = result
            self._by_path[media_rel] = result
            self._save_cache()
        return result
