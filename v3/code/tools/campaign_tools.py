"""Typed read-only retrieval, metric aggregation, and creative-compliance tools."""
from __future__ import annotations

import math
import re
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any

from .creative_index import CreativeIndex, detect_copy_language, evaluate_creative_compliance


def as_num(v: Any) -> float | None:
    try:
        return float(v) if v not in ("", None) else None
    except (TypeError, ValueError):
        return None


def div(a: float | None, b: float | None) -> float | None:
    return None if a is None or b in (None, 0) else a / b


def percent(n: float | None, d: float | None) -> float | None:
    return None if n is None or d in (None, 0) else 100.0 * n / d


def money(v: float) -> float:
    return round(float(v) + 1e-9, 2)


def fmt_ts(ms: int | float) -> str:
    sec = float(ms) / 1000.0
    if sec < 60:
        whole = int(sec)
        tenth = int(round((sec - whole) * 10))
        if tenth == 10:
            whole += 1
            tenth = 0
        return f"00:{whole:02d}" + (f".{tenth}" if tenth else "")
    return f"{int(sec // 60):02d}:{sec % 60:04.1f}"


class CampaignTools:
    """Typed read-only retrieval tools over the released brief, CSV, SQLite, and cached media sources."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.db: dict[str, sqlite3.Connection] = {}
        for n in (
            "case_scopes",
            "ad_limits",
            "ads",
            "delivery_report",
            "outcome_reports",
            "secondary_reports",
            "ab_tests",
            "video_segment_metrics",
        ):
            con = sqlite3.connect(self.root / "dataset" / f"{n}.sqlite")
            con.row_factory = sqlite3.Row
            self.db[n] = con

        self.scopes = [dict(x) for x in self.db["case_scopes"].execute("select * from case_scopes")]
        self.ads = [dict(x) for x in self.db["ads"].execute("select * from ads")]
        self.deliveries = [dict(x) for x in self.db["delivery_report"].execute("select * from delivery_report")]
        self.outcomes = [dict(x) for x in self.db["outcome_reports"].execute("select * from outcome_reports")]
        self.secondaries = [dict(x) for x in self.db["secondary_reports"].execute("select * from secondary_reports")]
        self.limits = [dict(x) for x in self.db["ad_limits"].execute("select * from ad_limits")]
        self.tests = [dict(x) for x in self.db["ab_tests"].execute("select * from ab_tests")]
        self.segments = [
            dict(x) for x in self.db["video_segment_metrics"].execute("select * from video_segment_metrics")
        ]

        self.ad_by = {x["ad_id"]: x for x in self.ads}
        self.scope_by = {x["scope_id"]: x for x in self.scopes}
        self.delivery_by = {x["delivery_id"]: x for x in self.deliveries}

        self.out_by: dict[str, list[dict]] = defaultdict(list)
        self.sec_by: dict[str, list[dict]] = defaultdict(list)
        self.test_by_delivery: dict[str, list[dict]] = defaultdict(list)
        self.segment_by_delivery: dict[str, list[dict]] = defaultdict(list)
        for x in self.outcomes:
            self.out_by[x["delivery_id"]].append(x)
        for x in self.secondaries:
            self.sec_by[x["delivery_id"]].append(x)
        for x in self.tests:
            self.test_by_delivery[x["delivery_id"]].append(x)
        for x in self.segments:
            self.segment_by_delivery[x["delivery_id"]].append(x)

        self.briefs: dict[str, dict[str, str]] = {}
        for path in (self.root / "dataset/campaign_briefs").glob("*.md"):
            text = path.read_text(encoding="utf-8")
            m = re.search(r"Campaign ID\*\* `([^`]+)`", text)
            if m:
                self.briefs[m.group(1)] = {
                    "path": str(path.relative_to(self.root / "dataset")),
                    "text": text,
                }

        self.join = sqlite3.connect(":memory:")
        self.join.row_factory = sqlite3.Row
        for name in (
            "case_scopes",
            "ads",
            "delivery_report",
            "outcome_reports",
            "secondary_reports",
            "ab_tests",
            "video_segment_metrics",
            "ad_limits",
        ):
            self.join.execute(
                f"ATTACH DATABASE ? AS {name}",
                (str(self.root / "dataset" / f"{name}.sqlite"),),
            )

        cache_file = self.root / "code/cache/creative_index.json"
        self.creative_index = CreativeIndex(cache_file)

    def get_campaign_brief(self, campaign_id: str, request: dict | None = None) -> dict:
        b = self.briefs.get(campaign_id)
        if not b:
            return {"campaign_id": campaign_id, "available": False}
        t = b["text"]

        def after(label: str) -> str | None:
            m = re.search(r"\*\*" + re.escape(label) + r"\*\*\s*(.*)", t)
            return m.group(1).strip() if m else None

        title = next((x[2:].strip() for x in t.splitlines() if x.startswith("# ")), None)
        result: dict[str, Any] = {
            "campaign_id": campaign_id,
            "available": True,
            "source_id": b["path"],
            "title": title,
            "primary_metric": after("Primary metric"),
            "qualifying_outcome": after("Qualifying outcome"),
            "total_budget_usd": self._currency_after(t, "Total budget"),
            "testing_allowance_usd": self._currency_after(t, "Testing allowance"),
            "decision_deadline": after("Decision deadline"),
            "raw": t,
        }
        if request:
            result.update(
                {
                    "request_objective": request.get("objective"),
                    "secondary_metric": request.get("secondary_metric"),
                    "secondary_operator": request.get("secondary_operator"),
                    "secondary_limit_pct": as_num(request.get("secondary_limit_pct")),
                }
            )
        return result

    @staticmethod
    def _currency_after(t: str, label: str) -> float | None:
        m = re.search(
            r"\*\*" + re.escape(label) + r"\*\*[^$\n]*\$?\s*([0-9][0-9,]*(?:\.[0-9]+)?)",
            t,
        )
        return float(m.group(1).replace(",", "")) if m else None

    def _active_limits(self, scope_ids: set[str] | list[str], as_of: str) -> dict[tuple[str, str], list[dict]]:
        sids = set(scope_ids)
        result: dict[tuple[str, str], list[dict]] = defaultdict(list)
        for x in self.limits:
            if x["scope_id"] not in sids or x["reported_on"] > as_of or x["effective_on"] > as_of:
                continue
            if re.search(r"next-cycle|not approved for the current booking|expired|revoked|too late to use", x["reason"], re.I):
                continue
            result[(x["ad_id"], x["scope_id"])].append(x)
        for vs in result.values():
            vs.sort(key=lambda x: (x["reported_on"], x["effective_on"], x["limit_id"]))
        return result

    def get_case_context(self, case_id: str, as_of: str, campaign_id: str | None = None) -> dict:
        ss = [s for s in self.scopes if s["case_id"] == case_id]
        ids = {s["scope_id"] for s in ss}
        active = self._active_limits(ids, as_of)
        limits = {f"{a}|{s}": v[-1] for (a, s), v in active.items()}
        peer_ads = {
            a["ad_id"]
            for a in self.ads
            if a["ad_source"] == "peer" and (campaign_id is None or a["campaign_id"] == campaign_id)
        }
        peer_scope_ids = {
            d["scope_id"] for d in self.deliveries if d["ad_id"] in peer_ads and d["delivery_date"] <= as_of
        }
        peers = [
            self.scope_by[x]
            for x in sorted(peer_scope_ids)
            if x in self.scope_by and self.scope_by[x]["case_id"] is None
        ]
        return {
            "case_id": case_id,
            "as_of": as_of,
            "scopes": ss,
            "scope_ids": sorted(ids),
            "eligible_scope_ids": [s["scope_id"] for s in ss if s["eligible"] == 1],
            "ineligible_scope_ids": [s["scope_id"] for s in ss if s["eligible"] == 0],
            "active_ad_limits": limits,
            "all_active_ad_limits": {f"{a}|{s}": v for (a, s), v in active.items()},
            "peer_scopes": peers,
            "peer_scope_ids": [s["scope_id"] for s in peers],
            "campaign_ads": [],
        }

    @staticmethod
    def _select_report(items: list[dict], as_of: str, value_key: str) -> tuple[dict | None, str]:
        eligible = [x for x in items if x["reported_on"] <= as_of]
        if not eligible:
            return None, "unavailable"
        signed = [
            x
            for x in eligible
            if x.get(value_key) is not None
            and re.search(r"signed|final|reconciliation", x.get("measurement_definition") or "", re.I)
            and not re.search(r"open|placeholder|incomplete", x.get("measurement_definition") or "", re.I)
        ]
        usable = [
            x
            for x in eligible
            if x.get(value_key) is not None
            and not re.search(
                r"placeholder|session denominator|operational dashboard|still open|incomplete",
                x.get("measurement_definition") or "",
                re.I,
            )
        ]
        pool = signed or usable
        if pool:
            chosen = max(pool, key=lambda x: (x["reported_on"], x["report_id"]))
            pending = [
                x
                for x in eligible
                if x.get(value_key) is None
                and (not x.get("settles_on") or x["settles_on"] >= chosen["reported_on"])
            ]
            newer = [x for x in pending if x["reported_on"] > chosen["reported_on"]]
            if newer:
                return max(newer, key=lambda x: (x["reported_on"], x["report_id"])), "pending"
            definition = chosen.get("measurement_definition") or ""
            status = (
                "partial_window"
                if re.search(r"open|placeholder|incomplete|operational", definition, re.I)
                else "confirmed"
            )
            if chosen.get("settles_on") and chosen["settles_on"] > as_of:
                status = "pending"
            return chosen, status
        pend = [x for x in eligible if x.get(value_key) is None]
        if pend:
            return max(pend, key=lambda x: (x["reported_on"], x["report_id"])), "pending"
        return max(eligible, key=lambda x: (x["reported_on"], x["report_id"])), "unavailable"

    def _delivery_records(self, scope_ids: list[str] | set[str], ad_ids: list[str] | set[str], as_of: str) -> list[dict]:
        s_set, a_set = set(scope_ids), set(ad_ids)
        return [
            d
            for d in self.deliveries
            if d["scope_id"] in s_set and d["ad_id"] in a_set and d["delivery_date"] <= as_of
        ]

    def _aggregate_deliveries(
        self,
        delivery_rows: list[dict],
        as_of: str,
        event: str,
        secondary_metric: str,
        operator: str,
        limit: float,
    ) -> dict:
        spend = sum(d["spend_usd"] for d in delivery_rows)
        impressions = sum(d["impressions"] for d in delivery_rows)
        clicks = sum(d["clicks"] for d in delivery_rows)
        inter = sum((d["interactions"] or 0) for d in delivery_rows)
        starts = sum((d["video_starts"] or 0) for d in delivery_rows)
        outcomes = []
        second = []
        funnel: dict[str, dict] = defaultdict(lambda: {"count": 0, "known": 0, "pending": 0, "sources": []})
        delivery_ids = []

        for d in delivery_rows:
            did = d["delivery_id"]
            delivery_ids.append(did)
            match = [x for x in self.out_by[did] if x["event"] == event and x["stage"] == "outcome"]
            row, status = self._select_report(match, as_of, "count")
            outcomes.append((row, status, did))

            evs: dict[str, list[dict]] = defaultdict(list)
            for x in self.out_by[did]:
                if x["stage"] == "funnel" and x["reported_on"] <= as_of:
                    evs[x["event"]].append(x)
            for name, rs in evs.items():
                rr, st = self._select_report(rs, as_of, "count")
                cell = funnel[name]
                if rr and rr["count"] is not None:
                    cell["count"] += rr["count"]
                    cell["known"] += 1
                elif st == "pending":
                    cell["pending"] += 1
                if rr:
                    cell["sources"].append(rr["report_id"])

            sr, ss = self._select_report(
                [x for x in self.sec_by[did] if x["metric"] == secondary_metric],
                as_of,
                "numerator",
            )
            second.append((sr, ss, did))

        known = [x for x in outcomes if x[0] is not None and x[0].get("count") is not None]
        outcome_count = sum(x[0]["count"] for x in known) if known else None
        outcome_status = self._combine_status([s for _, s, _ in outcomes], len(delivery_rows))

        secondary_known = [
            x
            for x in second
            if x[0] is not None and x[0].get("numerator") is not None and x[0].get("denominator") is not None
        ]
        num = sum(x[0]["numerator"] for x in secondary_known) if secondary_known else None
        den = sum(x[0]["denominator"] for x in secondary_known) if secondary_known else None
        # Zero denominator makes rate unavailable
        if den == 0:
            sec_status = "unavailable"
            sec_value = None
        else:
            sec_status = self._combine_status([s for _, s, _ in second], len(delivery_rows))
            sec_value = percent(num, den)
        meets = self._meets(sec_value, operator, limit) if sec_status == "confirmed" else None

        cpa = None if outcome_count is None else div(spend, outcome_count)
        return {
            "delivery_ids": delivery_ids,
            "spend_usd": money(spend),
            "impressions": impressions,
            "clicks": clicks,
            "interactions": inter,
            "video_starts": starts,
            "ctr_pct": round(percent(clicks, impressions), 4) if percent(clicks, impressions) is not None else None,
            "interaction_rate_pct": round(percent(inter, impressions), 4)
            if percent(inter, impressions) is not None
            else None,
            "primary_count": outcome_count,
            "primary_status": outcome_status,
            "primary_reports": [(r, s, did) for r, s, did in outcomes if r],
            "secondary": {
                "name": secondary_metric,
                "value": round(sec_value, 4) if sec_value is not None else None,
                "unit": "percent",
                "status": sec_status,
                "operator": operator,
                "limit": limit,
                "meets_limit": meets,
                "numerator": num,
                "denominator": den,
                "window_days": max((r["window_days"] for r, _, _ in secondary_known), default=None),
                "settles_on": max((r["settles_on"] for r, _, _ in second if r and r.get("settles_on")), default=None),
                "reports": [(r, s, did) for r, s, did in second if r],
            },
            "funnel": {
                k: {
                    "count": v["count"] if v["known"] else None,
                    "delivery_reports_observed": v["known"],
                    "pending_deliveries": v["pending"],
                    "source_ids": v["sources"],
                }
                for k, v in funnel.items()
            },
            "cost_per_outcome_usd": round(cpa, 4) if cpa is not None else None,
        }

    @staticmethod
    def _combine_status(statuses: list[str], n: int) -> str:
        if not n:
            return "unavailable"
        if all(s == "confirmed" for s in statuses):
            return "confirmed"
        if any(s == "pending" for s in statuses):
            return "pending" if not any(s == "confirmed" for s in statuses) else "partial_window"
        if any(s == "partial_window" for s in statuses) or (
            "confirmed" in statuses and any(s == "unavailable" for s in statuses)
        ):
            return "partial_window"
        return "unavailable"

    @staticmethod
    def _meets(value: float | None, operator: str, limit: float) -> bool | None:
        if value is None:
            return None
        return {
            "<=": value <= limit + 1e-9,
            "<": value < limit,
            ">=": value >= limit - 1e-9,
            ">": value > limit,
            "==": math.isclose(value, limit, abs_tol=1e-9),
            "=": math.isclose(value, limit, abs_tol=1e-9),
        }.get(operator)

    def query_performance_funnel(
        self,
        scope_ids: list[str],
        ad_ids: list[str],
        as_of: str,
        success_event: str,
        secondary_metric: str,
        secondary_operator: str,
        secondary_limit: float,
    ) -> list[dict]:
        if not scope_ids or not ad_ids:
            return []
        s_marks = ",".join("?" for _ in scope_ids)
        a_marks = ",".join("?" for _ in ad_ids)
        sql = (
            f"SELECT DISTINCT d.* FROM delivery_report.delivery_report d "
            f"JOIN case_scopes.case_scopes s ON s.scope_id=d.scope_id "
            f"JOIN ads.ads a ON a.ad_id=d.ad_id "
            f"WHERE d.scope_id IN ({s_marks}) AND d.ad_id IN ({a_marks}) AND d.delivery_date<=? "
            f"ORDER BY d.delivery_date, d.delivery_id"
        )
        joined = [dict(x) for x in self.join.execute(sql, tuple(scope_ids) + tuple(ad_ids) + (as_of,))]
        grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)
        for d in joined:
            grouped[(d["ad_id"], d["scope_id"])].append(d)
        out = []
        for (aid, sid), ds in grouped.items():
            metrics = self._aggregate_deliveries(
                ds, as_of, success_event, secondary_metric, secondary_operator, secondary_limit
            )
            ad_row = self.ad_by.get(aid, {})
            scope_row = self.scope_by.get(sid)
            out.append(
                {
                    "ad_id": aid,
                    "scope_id": sid,
                    "ad_source": ad_row.get("ad_source"),
                    "brand": ad_row.get("brand"),
                    "copy_language": detect_copy_language(ad_row.get("ad_copy")),
                    "audience_language": (scope_row or {}).get("language"),
                    "scope": scope_row,
                    "metrics": metrics,
                }
            )
        return out

    def inspect_ab_tests(
        self,
        campaign_id: str,
        scope_ids: list[str],
        as_of: str,
        success_event: str,
        secondary_metric: str,
        operator: str,
        limit: float,
    ) -> list[dict]:
        if not scope_ids:
            return []
        marks = ",".join("?" for _ in scope_ids)
        sql = (
            f"SELECT DISTINCT t.* FROM ab_tests.ab_tests t "
            f"JOIN delivery_report.delivery_report d ON d.delivery_id=t.delivery_id "
            f"JOIN ads.ads a ON a.ad_id=d.ad_id "
            f"JOIN case_scopes.case_scopes s ON s.scope_id=d.scope_id "
            f"WHERE a.campaign_id=? AND t.reported_on<=? AND d.delivery_date<=? AND s.scope_id IN ({marks}) "
            f"ORDER BY t.comparison_id, t.arm_id, t.delivery_id"
        )
        joined = [dict(x) for x in self.join.execute(sql, (campaign_id, as_of, as_of) + tuple(scope_ids))]
        relevant: dict[str, list[dict]] = defaultdict(list)
        for t in joined:
            relevant[t["comparison_id"]].append(t)

        result = []
        for comp, items in relevant.items():
            arms: dict[str, list[dict]] = defaultdict(list)
            for t in items:
                arms[t["arm_id"]].append(t)
            if len(arms) < 2:
                continue
            arms_out = []
            for arm, ts in sorted(arms.items()):
                ds = [self.delivery_by[t["delivery_id"]] for t in ts]
                m = self._aggregate_deliveries(ds, as_of, success_event, secondary_metric, operator, limit)
                arm_ads = sorted({d["ad_id"] for d in ds})
                arms_out.append(
                    {
                        "arm_id": arm,
                        "ad_ids": arm_ads,
                        "delivery_ids": [d["delivery_id"] for d in ds],
                        "spend_usd": m["spend_usd"],
                        "qualifying_outcomes": m["primary_count"],
                        "primary_status": m["primary_status"],
                        "cost_per_outcome_usd": m["cost_per_outcome_usd"],
                        "secondary": {k: v for k, v in m["secondary"].items() if k != "reports"},
                        "funnel": m["funnel"],
                    }
                )
            changed = list(dict.fromkeys(t["changed_element"] for t in items))
            fixed = list(dict.fromkeys(t["held_fixed"] for t in items))
            varied = []
            for text in changed:
                varied.extend(self._extract_varied(text))
            fixed_items = []
            for text in fixed:
                fixed_items.extend(self._extract_fixed(text))
            result.append(
                {
                    "comparison_id": comp,
                    "reported_on": max(t["reported_on"] for t in items),
                    "assignment_method": list(dict.fromkeys(t["assignment_method"] for t in items)),
                    "arms": arms_out,
                    "varied": list(dict.fromkeys(varied)) or changed,
                    "held_fixed": list(dict.fromkeys(fixed_items)) or fixed,
                    "design_text": {"changed_element": changed, "held_fixed": fixed},
                    "source_ids": [comp] + [t["delivery_id"] for t in items],
                }
            )
        return sorted(result, key=lambda x: x["comparison_id"])

    @staticmethod
    def _extract_varied(text: str) -> list[str]:
        s = text.strip()
        m = re.search(r"Primary ad copy language from ([^.]+)", s, re.I)
        if m:
            return [f"Primary ad copy language from {m.group(1).strip()}"]
        m = re.search(r"changed in both (.+?) and (.+?)(?:\.|$)", s, re.I)
        if m:
            return [m.group(1).strip(), m.group(2).strip()]
        m = re.search(r"changed from (.+?)(?:\.|$)", s, re.I)
        if m:
            return [m.group(1).strip()]
        m = re.search(r"changed (?:the |in )?(.+?)(?:\.|$)", s, re.I)
        if m:
            val = m.group(1).strip()
            if val.lower() == "presentation":
                return ["video playback presentation / creative cut"]
            return [val]
        return [s]

    @staticmethod
    def _extract_fixed(text: str) -> list[str]:
        m = re.search(r"Both arms shared ([^.]+)\.", text, re.I)
        if not m:
            return [text]
        s = re.sub(r"\s+and\s+", ", ", m.group(1), flags=re.I)
        return [x.strip().strip(",") for x in s.split(",") if x.strip().strip(",")]

    def _played_window_for_deliveries(self, delivery_rows: list[dict], as_of: str) -> tuple[int | None, int | None, list[dict]]:
        segs: list[dict] = []
        starts: list[int] = []
        ends: list[int] = []
        for d in delivery_rows:
            for s in self.segment_by_delivery[d["delivery_id"]]:
                if s["reported_on"] > as_of:
                    continue
                starts.append(s["segment_start_ms"])
                ends.append(s["segment_end_ms"])
                segs.append(s)
        return (min(starts) if starts else None, max(ends) if ends else None, segs)

    def inspect_creative_and_segments(
        self,
        ad_ids: list[str],
        scope_ids: list[str],
        as_of: str,
        include_media: bool = False,
        question: str = "",
    ) -> dict:
        wanted = list(dict.fromkeys(ad_ids))
        relevant_deliveries = self._delivery_records(scope_ids, wanted, as_of)
        by_ad: dict[str, list[dict]] = defaultdict(list)
        by_ad_scope: dict[tuple[str, str], list[dict]] = defaultdict(list)
        for d in relevant_deliveries:
            by_ad[d["ad_id"]].append(d)
            by_ad_scope[(d["ad_id"], d["scope_id"])].append(d)

        active_lims = self._active_limits(scope_ids, as_of)
        creative = []
        for aid in wanted:
            ad = self.ad_by.get(aid)
            if not ad:
                continue
            ds = by_ad.get(aid, [])
            p_start, p_end, _ = self._played_window_for_deliveries(ds, as_of)
            media_info = self.creative_index.describe_ad_media(ad.get("media_path"), p_start, p_end)

            segs = []
            for d in ds:
                for s in self.segment_by_delivery[d["delivery_id"]]:
                    if s["reported_on"] > as_of:
                        continue
                    starts = s["playbacks_at_start"]
                    clicks = s["cta_clicks"]
                    ref = f"{fmt_ts(s['segment_start_ms'])}–{fmt_ts(s['segment_end_ms'])}"
                    # Match segment scene note from indexed video segments
                    scene_note = None
                    for mp in media_info.get("paths", []):
                        for seg_idx in self.creative_index.assets.get(mp, {}).get("segments", []):
                            if seg_idx["end_ms"] > s["segment_start_ms"] + 150 and seg_idx["start_ms"] < s["segment_end_ms"] - 150:
                                scene_note = seg_idx["scene"]
                                break
                    segs.append(
                        {
                            "source_id": s["segment_report_id"],
                            "delivery_id": s["delivery_id"],
                            "scope_id": d["scope_id"],
                            "segment_start_ms": s["segment_start_ms"],
                            "segment_end_ms": s["segment_end_ms"],
                            "reference": ref,
                            "scene_note": scene_note,
                            "playbacks_at_start": starts,
                            "playbacks_at_end": s["playbacks_at_end"],
                            "cta_clicks": clicks,
                            "cta_clicks_per_100_starts": round(100.0 * clicks / starts, 4)
                            if clicks is not None and starts
                            else None,
                            "reported_on": s["reported_on"],
                        }
                    )
            segs.sort(key=lambda x: (x["cta_clicks_per_100_starts"] is None, -(x["cta_clicks_per_100_starts"] or 0)))

            # Per-scope creative compliance check
            compliance_by_scope = {}
            for sid in scope_ids:
                scope_ds = by_ad_scope.get((aid, sid), [])
                if not scope_ds and not any(k == (aid, sid) for k in active_lims):
                    continue
                s_start, s_end, _ = self._played_window_for_deliveries(scope_ds, as_of)
                s_media = self.creative_index.describe_ad_media(ad.get("media_path"), s_start, s_end)
                lim_rows = active_lims.get((aid, sid), [])
                lim_reason = lim_rows[-1]["reason"] if lim_rows else None
                comp = evaluate_creative_compliance(
                    ad, s_media, lim_reason, question=question, played_start_ms=s_start, played_end_ms=s_end
                )
                comp["limit_id"] = lim_rows[-1]["limit_id"] if lim_rows else None
                comp["played_window_ref"] = s_media.get("played_window_ref")
                compliance_by_scope[sid] = comp

            creative.append(
                {
                    "ad_id": aid,
                    "campaign_id": ad["campaign_id"],
                    "ad_source": ad["ad_source"],
                    "brand": ad["brand"],
                    "ad_copy": ad["ad_copy"],
                    "cta": ad["cta"],
                    "media_path": ad["media_path"],
                    "media_paths": media_info.get("paths", []),
                    "visual_description": media_info.get("visual_summary"),
                    "played_window_summary": media_info.get("played_window_summary"),
                    "played_window_ref": media_info.get("played_window_ref"),
                    "visual_tags": media_info.get("tags", []),
                    "visible_text": media_info.get("visible_text", []),
                    "language_detected": detect_copy_language(ad.get("ad_copy")),
                    "visual_tags_available": bool(media_info.get("visual_summary")),
                    "media_inspected": bool(media_info.get("visual_summary")),
                    "video_segments": segs,
                    "compliance_by_scope": compliance_by_scope,
                }
            )
        return {
            "ads": creative,
            "note": "Multimodal creative index loaded from verified local inspection of dataset/media assets.",
        }

    def peer_context(self, question: str, campaign_id: str, as_of: str, event: str) -> list[dict]:
        brands = [a["brand"] for a in self.ads if a["ad_source"] == "peer" and a["brand"].lower() in question.lower()]
        match_ads = [
            a
            for a in self.ads
            if a["ad_source"] == "peer"
            and (
                a["brand"] in brands
                or a["ad_id"].lower() in question.lower()
                or (a["campaign_id"] == campaign_id and re.search(r"\b(?:peer|competitor|borrow)\b", question, re.I))
            )
        ]
        out = []
        for a in match_ads:
            for d in self.deliveries:
                if d["ad_id"] != a["ad_id"] or d["delivery_date"] > as_of:
                    continue
                s = self.scope_by.get(d["scope_id"])
                rr = [r for r in self.out_by[d["delivery_id"]] if r["event"] == event and r["reported_on"] <= as_of]
                ro, st = self._select_report(rr, as_of, "count")
                out.append(
                    {
                        "ad_id": a["ad_id"],
                        "brand": a["brand"],
                        "scope": s,
                        "delivery": d,
                        "outcome": ro,
                        "outcome_status": st,
                        "ad": a,
                    }
                )
        return out

    def validate_plan_constraints(self, request: dict, plan: dict, context: dict, performance: list[dict]) -> list[str]:
        issues: list[str] = []
        budget = float(request["budget_usd"])
        total = sum(float(a["allocation_usd"]) for a in plan["allocations_json"])
        un = float(plan["unallocated_budget_usd"])
        if abs(total + un - budget) > 0.011:
            issues.append("rollout allocations and unallocated budget do not equal request budget")
        if total > budget + 0.011:
            issues.append("rollout allocations exceed request budget")

        scopes = {s["scope_id"]: s for s in context["scopes"]}
        spent_scope: dict[str, float] = defaultdict(float)
        spent_ad: dict[tuple[str, str], float] = defaultdict(float)
        pmap = {(x["ad_id"], x["scope_id"]): x for x in performance}
        m_out_map = {(m["ad_variant_id"], m["scope"]["scope_id"]): m for m in plan.get("decision_metrics_json", [])}

        for a in plan["allocations_json"]:
            aid = a["ad_variant_id"]
            sid = a["scope"]["scope_id"]
            amt = float(a["allocation_usd"])
            s = scopes.get(sid)
            if not s or s["case_id"] != request["case_id"] or s["eligible"] != 1:
                issues.append(f"{aid}/{sid} uses ineligible or wrong-case scope")
            if not self.ad_by.get(aid) or self.ad_by[aid]["campaign_id"] != request["campaign_id"] or self.ad_by[aid]["ad_source"] != "campaign":
                issues.append(f"{aid} is not a client campaign ad")
            if amt <= 0:
                issues.append(f"{aid}/{sid} allocation must be positive")
            if s and s["max_spend_usd"] is not None:
                spent_scope[sid] += amt
                if spent_scope[sid] > float(s["max_spend_usd"]) + 0.011:
                    issues.append(f"{sid} cumulative scope cap exceeded")
            spent_ad[(aid, sid)] += amt
            active = context["active_ad_limits"].get(f"{aid}|{sid}")
            if active and active["max_spend_usd"] is not None and spent_ad[(aid, sid)] > float(active["max_spend_usd"]) + 0.011:
                issues.append(f"{aid}/{sid} ad spend cap exceeded")
            perf = pmap.get((aid, sid))
            if active and active["remaining_capacity"] is not None and perf:
                cpa = perf["metrics"]["cost_per_outcome_usd"]
                if cpa is None or spent_ad[(aid, sid)] > float(active["remaining_capacity"]) * cpa + 0.011:
                    issues.append(f"{aid}/{sid} remaining outcome capacity exceeded or cannot be priced")
            if not perf or perf["metrics"]["primary_status"] != "confirmed":
                issues.append(f"{aid}/{sid} has no fully settled qualifying outcome evidence")
            mout = m_out_map.get((aid, sid), {})
            if mout.get("creative_compliant") is False:
                issues.append(f"{aid}/{sid} failed creative/placement compliance check")
            sec_out = (mout.get("secondary") or {})
            if sec_out.get("meets_limit") is not True:
                issues.append(f"{aid}/{sid} has no confirmed passing secondary evidence")
        return issues
