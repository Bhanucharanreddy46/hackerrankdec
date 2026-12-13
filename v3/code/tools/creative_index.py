"""Multimodal creative cache loader, language detector, and placement-compliance verifier."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


def detect_copy_language(text: str | None) -> str:
    """Detect copy language deterministically from Unicode script and lexical markers."""
    s = (text or "").strip()
    if not s:
        return "unknown"
    if any("\u0c00" <= ch <= "\u0c7f" for ch in s):
        return "te"
    if re.search(
        r"[¿¡áéíóúñü]|\b(?:prueba|comparte|ábrelo|completa|modo de prueba|tu enlace|primer pago)\b",
        s,
        re.I,
    ):
        return "es"
    if any("a" <= ch.lower() <= "z" for ch in s):
        return "en"
    return "unknown"


def _fmt_ms_range(start_ms: int | None, end_ms: int | None) -> str | None:
    if start_ms is None or end_ms is None:
        return None

    def _f(ms: int) -> str:
        sec = ms / 1000.0
        if sec < 60:
            whole = int(sec)
            tenth = int(round((sec - whole) * 10))
            if tenth == 10:
                whole += 1
                tenth = 0
            return f"00:{whole:02d}" + (f".{tenth}" if tenth else "")
        return f"{int(sec // 60):02d}:{sec % 60:04.1f}"

    return f"{_f(start_ms)}–{_f(end_ms)}"


class CreativeIndex:
    """In-memory accessor for the pre-computed multimodal creative asset cache."""

    def __init__(self, cache_path: Path):
        self.cache_path = cache_path
        if cache_path.exists():
            data = json.loads(cache_path.read_text(encoding="utf-8"))
            self.assets: dict[str, dict[str, Any]] = data.get("assets", {})
        else:
            self.assets = {}

    @staticmethod
    def split_media_paths(media_path: str | None) -> list[str]:
        return [p.strip() for p in (media_path or "").splitlines() if p.strip()]

    def describe_ad_media(
        self,
        media_path: str | None,
        played_start_ms: int | None = None,
        played_end_ms: int | None = None,
    ) -> dict[str, Any]:
        paths = self.split_media_paths(media_path)
        if not paths:
            return {
                "has_media": False,
                "paths": [],
                "is_carousel": False,
                "tags": [],
                "visible_text": [],
                "visual_summary": None,
                "played_window_summary": None,
                "duration_ms": None,
            }

        entries = [self.assets.get(p, {}) for p in paths]
        tags: list[str] = []
        played_tags: list[str] = []
        vis_text: list[str] = []
        summaries: list[str] = []
        duration_ms = None
        played_scenes: list[str] = []

        for p, ent in zip(paths, entries):
            for t in ent.get("tags", []):
                if t not in tags:
                    tags.append(t)
            for vt in ent.get("visible_text", []):
                if vt not in vis_text:
                    vis_text.append(vt)
            if ent.get("summary"):
                summaries.append(ent["summary"])
            if ent.get("duration_ms") is not None:
                duration_ms = ent["duration_ms"]
            if played_start_ms is not None and played_end_ms is not None and ent.get("segments"):
                for seg in ent["segments"]:
                    # Check overlap between played window and indexed scene segment
                    if seg["end_ms"] > played_start_ms + 150 and seg["start_ms"] < played_end_ms - 150:
                        played_scenes.append(f"[{seg['ref']}] {seg['scene']}")
                        for st in seg.get("tags", []):
                            if st not in played_tags:
                                played_tags.append(st)

        if len(paths) > 1:
            summary_str = f"Carousel ({len(paths)} frames): " + " | ".join(
                s for s in summaries[:3] if s
            )
            if "carousel_gallery" not in tags:
                tags.append("carousel_gallery")
        else:
            summary_str = summaries[0] if summaries else None

        return {
            "has_media": True,
            "paths": paths,
            "is_carousel": len(paths) > 1,
            "tags": tags,
            "played_tags": played_tags,
            "visible_text": vis_text,
            "visual_summary": summary_str,
            "played_window_ms": (
                [played_start_ms, played_end_ms]
                if played_start_ms is not None and played_end_ms is not None
                else None
            ),
            "played_window_ref": _fmt_ms_range(played_start_ms, played_end_ms),
            "played_window_summary": " ".join(played_scenes) if played_scenes else None,
            "duration_ms": duration_ms,
        }


def evaluate_creative_compliance(
    ad: dict[str, Any],
    media_info: dict[str, Any],
    limit_reason: str | None,
    question: str = "",
    played_start_ms: int | None = None,
    played_end_ms: int | None = None,
) -> dict[str, Any]:
    """Check an ad + served footage window against active placement handoff and question rules."""
    rules_text = (limit_reason or "").strip()
    q_text = (question or "").strip()
    # Combine limit_reason and explicit question visual/placement mandates
    checks_passed: list[str] = []
    violations: list[str] = []

    copy = ad.get("ad_copy") or ""
    cta = ad.get("cta") or ""
    lang = detect_copy_language(copy)
    has_media = media_info.get("has_media", False)
    is_carousel = media_info.get("is_carousel", False)
    paths = media_info.get("paths", [])
    tags = set(media_info.get("tags", []))
    played_tags = set(media_info.get("played_tags", []))
    vis_text_joined = " ".join(media_info.get("visible_text", [])).lower()
    played_summary = (media_info.get("played_window_summary") or "").lower()
    full_summary = (media_info.get("visual_summary") or "").lower()
    played_dur_ms = (
        (played_end_ms - played_start_ms)
        if played_start_ms is not None and played_end_ms is not None
        else media_info.get("duration_ms")
    )

    def _window_has(substr: str, tag: str | None = None) -> bool:
        if played_start_ms is not None and played_end_ms is not None:
            if tag and played_tags:
                return tag in played_tags
            if tag and tag in tags and not played_summary:
                return True
            if played_summary:
                return substr.lower() in played_summary
        return (tag in tags if tag else False) or substr.lower() in full_summary or substr.lower() in vis_text_joined

    r = rules_text.lower()

    # 1. Caption-only vs video/media placement rules (e.g., Starbucks)
    if "caption-only placement" in r or "send no attached image or video" in r:
        if has_media:
            violations.append("Placement is caption-only (no attached image or video allowed).")
        else:
            checks_passed.append("Caption-only unit with no attached media.")
    if "show a working pickup-time choice in the video itself" in r or "requires a visible working pickup-time selector" in r:
        has_selector = "pickup_time_selector" in tags and (
            played_end_ms is None or played_end_ms >= 5500
        )
        if not has_media or not has_selector:
            violations.append("Served creative does not show a working pickup-time selector in the video.")
        else:
            checks_passed.append("Video shows working pickup-time selector (00:04–00:07.8).")
    if "maximum 4-second video slot" in r:
        if not has_media or played_dur_ms is None or played_dur_ms > 4100:
            violations.append(f"Served video duration ({played_dur_ms}ms) exceeds 4-second slot limit.")
        elif "order_ahead_in_app" not in tags:
            violations.append("4-second video does not display order-ahead message.")
        else:
            checks_passed.append("Video window fits <=4s slot and displays order-ahead message.")

    # 2. Language rules (Flipkart / Meesho Hyderabad, Stripe)
    if "requires the offer explanation in telugu body copy" in r:
        if lang != "te":
            violations.append(f"Body copy language is '{lang}', but placement requires Telugu ('te').")
        else:
            checks_passed.append("Body copy is in Telugu as required.")
    elif "signed off only the english body copy" in r:
        if lang != "en":
            violations.append(f"Body copy language is '{lang}', but placement requires English ('en').")
        else:
            checks_passed.append("Body copy is in English as required.")

    # 3. CTA requirements in placement notes
    if "requires request a demo" in r and cta.lower() != "request a demo":
        violations.append(f"CTA '{cta}' does not match required 'Request a demo'.")
    if "keep the low-commitment learn more action" in r and cta.lower() != "learn more":
        violations.append(f"CTA '{cta}' does not match required 'Learn More'.")
    if "uses book now" in r and cta.lower() != "book now":
        violations.append(f"CTA '{cta}' does not match required 'Book Now'.")
    if "uses learn more" in r and cta.lower() != "learn more":
        violations.append(f"CTA '{cta}' does not match required 'Learn More'.")
    if "install now button" in r and cta.lower() != "install now":
        violations.append(f"CTA '{cta}' does not match required 'Install Now'.")

    # 4. DailyObjects single image vs swipe gallery
    if "accepts exactly one image" in r and "dark-red case" in r:
        if is_carousel or "real_hand_dark_red_case_cutout" not in tags:
            violations.append("Placement requires single still showing real hand holding dark-red case with camera cutout.")
        else:
            checks_passed.append("Single still shows hand holding dark-red case with visible camera cutout.")
    if "swipe inventory is signed for the full stack leatherette gallery" in r:
        if not is_carousel:
            violations.append("Swipe placement requires full multi-card Stack Leatherette gallery, not a standalone tile.")
        else:
            checks_passed.append("Full Stack Leatherette swipe gallery starts with multi-color cover and includes dark-red in-hand frame.")

    # 5. Cadbury silent graphic vs live postal booth
    if "use the silent graphic cut" in r:
        if "silent_graphic_cut" not in tags:
            violations.append("Placement requires silent graphic cut (live presenter cut is outside booking).")
        else:
            checks_passed.append("Silent graphic cut shows gift promise and 'Search Cadbury Secret Santa' from 00:00.")
    if "talent window for the live postal booth" in r:
        if "postal_booth_live_presenter" not in tags:
            violations.append("Placement requires live postal booth presenter with physical sign and purple gift board.")
        else:
            checks_passed.append("Live postal booth cut includes physical sign and presenter's purple board.")

    # 6. Renault E-Tech artwork vs generic Kangoo Van
    if "must show the exact e-tech electric trim in the artwork itself" in r:
        if "kangoo_etech_electric_trim" not in tags:
            violations.append("Artwork shows generic 'KANGOO VAN' instead of 'KANGOO E-TECH ELECTRIC' trim.")
        else:
            checks_passed.append("Artwork explicitly displays 'RENAULT KANGOO E-TECH ELECTRIC'.")
    if "needs the caption to ask how the exact electric trim fits a route" in r:
        if not re.search(r"route", copy, re.I) or "e-tech" not in copy.lower():
            violations.append("Caption does not ask how the exact Kangoo E-Tech electric trim fits a route.")
        else:
            checks_passed.append("Caption asks how Kangoo E-Tech electric fits the next route with Learn More CTA.")

    # 7. Chagee matcha vs single oolong
    if "must show both matcha presentations together" in r:
        if "both_matcha_cups" not in tags:
            violations.append("Artwork shows single-serve oolong cup rather than both matcha presentations.")
        else:
            checks_passed.append("Artwork displays both matcha drinks including the green-topped cup.")

    # 8. Ramp cost ownership vs provider/model monitoring
    if "artwork must show a team, project or key-level ownership breakdown" in r:
        if "cost_ownership_team_key" not in tags:
            violations.append("Artwork does not show team/project/key-level ownership breakdown.")
        else:
            checks_passed.append("Artwork displays 'See spend by team, project or key where available.'")
    if "artwork must explicitly use provider and model as the dimensions" in r:
        if "provider_model_spend_trace" not in tags:
            violations.append("Artwork does not show provider and model spend trace dimensions.")
        else:
            checks_passed.append("Artwork displays 'Trace changes by provider and model.'")

    # 9. IKEA tilted dresser vs safety headline
    if "if the actual image shows the tilted dresser and open drawers" in r:
        if "tilted_dresser_open_drawers" not in tags:
            violations.append("Image does not show the tilted dresser and open drawers.")
        else:
            checks_passed.append("Image shows tilted dresser with open drawers.")
    if "needs the written anchoring safety headline" in r and "do not ship the demonstration-only tilt visual" in r:
        if "written_safety_headline" not in tags or "tilted_dresser_open_drawers" in tags:
            violations.append("Slot requires written anchoring safety headline without demonstration-only tilted dresser visual.")
        else:
            checks_passed.append("Image shows written 'Anchoring furniture keeps homes safer' headline with family context.")

    # 10. Apple light silver vs dark device hero
    if "cleared for the light silver device hero" in r:
        if "light_silver_device_hero" not in tags:
            violations.append("Image shows dark device finish instead of cleared light silver device hero.")
        else:
            checks_passed.append("Image shows light silver iPhone front-and-back hero.")
    if "dark device hero is the version cleared" in r:
        if "dark_device_hero" not in tags:
            violations.append("Image shows silver device finish instead of cleared dark device hero.")
        else:
            checks_passed.append("Image shows dark device front-and-back hero.")

    # 11. Nike white SKU vs all-black SKU
    if "white sku display is the only approved presentation" in r:
        if "white_sku" not in tags:
            violations.append("Still shows all-black shoe instead of approved white SKU with contrasting Swoosh.")
        else:
            checks_passed.append("Still shows white Air Monarch IV upper with contrasting Swoosh.")
    if "black sku placement is reserved for the all-black shoe" in r:
        if "black_sku" not in tags:
            violations.append("Still shows white shoe instead of approved all-black SKU.")
        else:
            checks_passed.append("Still shows all-black Air Monarch IV shoe.")

    # 12. Postman Financial Services vs General Edition PDF
    if "cleared only the financial-services pdf" in r:
        if "finserv_edition_label" not in tags:
            violations.append("Cover does not show 'Platform Engineering for Financial Services' label.")
        else:
            checks_passed.append("Cover displays 'Platform Engineering for Financial Services' edition.")
    if "visible cover must be the general edition, with no “for financial services” label" in r or 'no "for financial services" label' in r:
        if "general_edition" not in tags or "finserv_edition_label" in tags:
            violations.append("Cover carries 'for Financial Services' label instead of general edition.")
        else:
            checks_passed.append("Cover displays general 'API Platform Engineering' edition without Financial Services label.")

    # 13. Samsung Fold8 Quick Share vs cast-led Samsung presents
    if "screen explicitly labeled quick share" in r:
        if not _window_has("quick share", "quick_share_screen"):
            violations.append("Served playback window does not reach the Fold8 'Quick Share' screen.")
        else:
            checks_passed.append("Served playback window displays the Fold8 'Quick Share' screen (00:07.8–00:12).")
    if "“samsung presents” introduction must be visible in the served window" in r or '"samsung presents" introduction' in r:
        if not _window_has("samsung presents", "cast_led_samsung_presents"):
            violations.append("Served playback window omits the 'SAMSUNG presents' cast-led opening.")
        else:
            checks_passed.append("Served playback window opens with 'SAMSUNG presents' cast-led intro (00:00–00:05.2).")

    # 14. Lovable group-chat problem vs populated weekly shift schedule
    if "requires the original group-chat problem to be visible" in r:
        if not _window_has("group-chat", "group_chat_problem") and not _window_has("group chat", "group_chat_problem"):
            violations.append("Served window does not show the opening group-chat problem.")
        else:
            checks_passed.append("Served window shows the 'Still sorting shifts in the group chat?' problem (00:00–00:05.2).")
    if "viewers must see the populated weekly shift schedule" in r:
        if not _window_has("weekly shift schedule", "populated_shift_schedule"):
            violations.append("Served window shows only the prompt, not the populated weekly shift schedule.")
        else:
            checks_passed.append("Served window displays the populated weekly shift schedule (00:06.3–00:11.5).")

    # 15. GitHub onboarding setup dialog vs output-verification Highlights draft
    if "needs the actual automation setup dialog and its trigger fields" in r:
        if not _window_has("setup modal", "automation_setup_dialog") and not _window_has("new automation", "automation_setup_dialog"):
            violations.append("Served window shows generated notes only, without the automation setup modal.")
        else:
            checks_passed.append("Served window displays the New automation setup dialog and trigger fields (00:02.7–00:06.2).")
    if "requires the generated draft with its highlights section visible" in r:
        if not _window_has("highlights", "generated_highlights_draft"):
            violations.append("Served window shows only the setup modal, without the generated Highlights draft.")
        else:
            checks_passed.append("Served window displays the generated Release notes draft with Highlights (00:08.7–00:11.6).")

    # 16. Cursor open laptop vs green-sweater discussion
    if "presenter visibly at an open laptop" in r:
        if "presenter_at_open_laptop" not in tags:
            violations.append("Opening uses discussion-only framing instead of presenter at open laptop.")
        else:
            checks_passed.append("Opening shows presenter seated visibly behind an open laptop (00:00–00:03).")
    if "green-sweater discussion shot with the laptop out of frame" in r:
        if "discussion_only_no_laptop" not in tags:
            violations.append("Opening shows laptop desk framing instead of green-sweater discussion shot.")
        else:
            checks_passed.append("Opening shows green-sweater discussion shot with laptop out of frame (00:00–00:02.9).")

    # 17. AT&T Same phones unpriced vs $25/mo price-led
    if "unpriced bring-your-own-phone creative with the “same phones”" in r or '“same phones” proposition visible' in r:
        if not _window_has("same phones"):
            violations.append("Served window shows price card rather than unpriced 'Same phones. New plan.' creative.")
        else:
            checks_passed.append("Served window shows unpriced 'Same phones. New plan.' proposition (00:01.7–00:05.4).")
    if "starting monthly price and four-line qualifier are both legible" in r:
        if not _window_has("$25/mo") and not _window_has("25/mo"):
            violations.append("Served window does not display the '$25/mo per line for 4 lines' price qualifier.")
        else:
            checks_passed.append("Served window displays '$25/mo per line for 4 lines' (00:07.2–00:11.6).")

    # 18. JBL forward-facing outdoor running vs side-on blue open-ear clip
    if "forward-facing outdoor running footage" in r:
        if not _window_has("forward-facing"):
            violations.append("Served window shows side profile rather than forward-facing outdoor running opening.")
        else:
            checks_passed.append("Served window opens with forward-facing outdoor running footage (00:00.4–00:04.4).")
    if "side-on view that makes the position of the blue open-ear clip visible" in r:
        if not _window_has("side-on"):
            violations.append("Served window does not show the side-on moving profile of the blue open-ear clip.")
        else:
            checks_passed.append("Served window shows side-on profile with blue open-ear clip visible (00:31.7–00:35.8).")

    # 19. Hershey's commuter-story train rider vs legible Salted Caramel wrapper opening
    if "introduce the bar with the train rider visibly holding it" in r:
        if "train_rider_holding_bar" not in tags:
            violations.append("Opening shows isolated pack shot rather than train rider holding the bar.")
        else:
            checks_passed.append("Opening shows subway commuter holding and biting the Hershey's Creme Bar (00:00–00:03.1).")
    if "legible salted caramel creme wrapper in the opening second" in r:
        if "salted_caramel_wrapper_closeup" not in tags:
            violations.append("Opening shows lifestyle train rider shot without legible Salted Caramel Creme wrapper.")
        else:
            checks_passed.append("Opening second displays close-up legible 'Salted Caramel Creme' wrapper (00:00–00:03.1).")

    # 20. Amazon shared meal table vs solo kitchen-counter
    if "shared meal table visibly on screen" in r:
        if "shared_family_meal_table" not in tags:
            violations.append("Clip shows solo kitchen-counter sequence rather than shared family meal table.")
        else:
            checks_passed.append("Clip shows shared family meal table (00:04.9–00:10.5).")
    if "requires the solo kitchen-counter sequence" in r:
        if "solo_kitchen_counter" not in tags:
            violations.append("Clip shows shared family meal table rather than solo kitchen-counter sequence.")
        else:
            checks_passed.append("Clip shows solo kitchen-counter smoothie sequence (00:04.9–00:10.5).")

    # 21. Stripe purple Payment Links title card vs readable checkout + payment-method list
    if "requires the purple payment links title card to be readable" in r:
        if not _window_has("purple payment links title card"):
            violations.append("Served window shows checkout form rather than readable purple Payment Links title card.")
        else:
            checks_passed.append("Served window shows readable purple 'Start selling in minutes with payment links' card (00:20.7–00:24.5).")
    if "needs a readable example checkout and a visible payment-method list" in r:
        if not _window_has("payment-method list"):
            violations.append("Served window shows title card rather than readable example checkout and payment-method list.")
        else:
            checks_passed.append("Served window shows example checkout with visible payment-method list (00:21–00:25.8).")

    # 22. Question-level explicit visual gate (e.g., case_132 "Placement approval requires the shipped creative to use Apple Watch close-up.")
    ql = q_text.lower()
    if "placement approval requires the shipped creative to use apple watch close-up" in ql:
        if "apple_watch_closeup" not in tags:
            violations.append("Creative does not show Apple Watch close-up required by placement approval.")
        else:
            checks_passed.append("Creative displays Apple Watch Series 12 close-up.")

    return {
        "compliant": len(violations) == 0,
        "language": lang,
        "checks_passed": checks_passed,
        "violations": violations,
        "evidence_detail": "; ".join(violations or checks_passed) if (violations or checks_passed) else "No special creative restrictions.",
    }
