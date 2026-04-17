"""
Binance Square Trend Analyzer
Tracks symbol mention frequency, engagement, and computes
Social Heat Scores over rolling time windows.
"""

import time
import json
import logging
from collections import defaultdict, deque
from dataclasses import dataclass, field, asdict
from typing import Optional
from pathlib import Path

from collector import SymbolMention

log = logging.getLogger(__name__)

# ── Time windows (seconds) ─────────────────────────────────────────────
WINDOW_1H = 3600
WINDOW_6H = 21600
WINDOW_24H = 86400

STATE_FILE = Path(__file__).parent / "state.json"


@dataclass
class SymbolMetrics:
    """Computed metrics for a single symbol."""
    code: str
    symbol: str
    # Mention counts by window
    mentions_1h: int = 0
    mentions_6h: int = 0
    mentions_24h: int = 0
    # Previous-window counts (for velocity)
    mentions_prev_1h: int = 0
    # Engagement
    total_likes: int = 0
    total_shares: int = 0
    total_comments: int = 0
    avg_engagement: float = 0.0
    # Engagement from verified/high-follower creators
    influencer_mentions: int = 0
    # Price (latest)
    price: Optional[float] = None
    price_change_24h: Optional[float] = None
    sparkline: list = field(default_factory=list)
    # Computed scores
    mention_velocity: float = 0.0   # % change in mentions (current 1h vs prev 1h)
    engagement_score: float = 0.0
    heat_score: float = 0.0
    # Classification
    is_rapid_riser: bool = False
    is_new_entry: bool = False
    first_seen: float = 0.0
    last_seen: float = 0.0


@dataclass
class MentionRecord:
    """A lightweight mention record for time-series storage."""
    timestamp: float
    like_count: int = 0
    share_count: int = 0
    comment_count: int = 0
    creator_followers: int = 0
    creator_verified: bool = False
    post_id: str = ""


class TrendAnalyzer:
    """
    Maintains rolling-window mention stores per symbol and computes
    Social Heat Scores for trending detection.
    """

    def __init__(self):
        # symbol_code → deque of MentionRecord (pruned to 24h)
        self._mentions: dict[str, deque] = defaultdict(lambda: deque(maxlen=10000))
        # symbol_code → first seen timestamp
        self._first_seen: dict[str, float] = {}
        # symbol_code → latest price data
        self._prices: dict[str, dict] = {}
        # symbol_code → latest symbol pair string
        self._symbols: dict[str, str] = {}

    def ingest(self, mentions: list[SymbolMention]) -> None:
        """Ingest a batch of symbol mentions from the collector."""
        now = time.time()

        for m in mentions:
            code = m.code
            if not code:
                continue

            # Track first seen
            if code not in self._first_seen:
                self._first_seen[code] = now

            # Store symbol pair
            if m.symbol:
                self._symbols[code] = m.symbol

            # Update price data (use latest available)
            if m.price is not None or m.price_change_24h is not None:
                existing = self._prices.get(code, {})
                self._prices[code] = {
                    "price": m.price if m.price is not None else existing.get("price"),
                    "price_change_24h": m.price_change_24h if m.price_change_24h is not None else existing.get("price_change_24h"),
                    "sparkline": m.sparkline or existing.get("sparkline", []),
                    "is_rapid_riser": getattr(m, "is_rapid_riser", False) or existing.get("is_rapid_riser", False),
                }

            # Add mention record
            self._mentions[code].append(MentionRecord(
                timestamp=m.timestamp or now,
                like_count=m.like_count,
                share_count=m.share_count,
                comment_count=m.comment_count,
                creator_followers=m.creator_followers,
                creator_verified=m.creator_verified,
                post_id=m.post_id,
            ))

        # Prune old data
        self._prune(now)
        log.info(f"Ingested {len(mentions)} mentions, tracking {len(self._mentions)} symbols")

    def _prune(self, now: float) -> None:
        """Remove mentions older than 24h."""
        cutoff = now - WINDOW_24H
        empty_codes = []
        for code, records in self._mentions.items():
            while records and records[0].timestamp < cutoff:
                records.popleft()
            if not records:
                empty_codes.append(code)
        for code in empty_codes:
            del self._mentions[code]
            self._first_seen.pop(code, None)
            self._prices.pop(code, None)
            self._symbols.pop(code, None)

    def compute_metrics(self) -> list[SymbolMetrics]:
        """Compute metrics for all tracked symbols, sorted by heat score."""
        now = time.time()
        cutoff_1h = now - WINDOW_1H
        cutoff_prev_1h = now - (2 * WINDOW_1H)
        cutoff_6h = now - WINDOW_6H
        cutoff_24h = now - WINDOW_24H

        results = []

        for code, records in self._mentions.items():
            if not records:
                continue

            # Partition mentions by time window
            mentions_1h = []
            mentions_prev_1h = []
            mentions_6h = []
            mentions_24h = list(records)

            for r in records:
                if r.timestamp >= cutoff_1h:
                    mentions_1h.append(r)
                elif r.timestamp >= cutoff_prev_1h:
                    mentions_prev_1h.append(r)
                if r.timestamp >= cutoff_6h:
                    mentions_6h.append(r)

            count_1h = len(mentions_1h)
            count_prev_1h = len(mentions_prev_1h)
            count_6h = len(mentions_6h)
            count_24h = len(mentions_24h)

            # Engagement totals (from 24h window)
            total_likes = sum(r.like_count for r in mentions_24h)
            total_shares = sum(r.share_count for r in mentions_24h)
            total_comments = sum(r.comment_count for r in mentions_24h)
            avg_engagement = (
                (total_likes + total_shares * 2 + total_comments * 3) / max(count_24h, 1)
            )
            influencer_mentions = sum(
                1 for r in mentions_24h
                if r.creator_verified or r.creator_followers >= 10000
            )

            # Mention velocity: % change current 1h vs previous 1h
            if count_prev_1h > 0:
                mention_velocity = ((count_1h - count_prev_1h) / count_prev_1h) * 100
            elif count_1h > 0:
                mention_velocity = 100.0  # new activity
            else:
                mention_velocity = 0.0

            # Engagement score (normalized 0-100 scale, log-based)
            import math
            raw_eng = total_likes + total_shares * 2 + total_comments * 3
            engagement_score = min(math.log1p(raw_eng) * 10, 100)

            # Heat Score = mention_velocity_component * 0.6 + engagement_component * 0.4
            # Normalize velocity to 0-100 (cap at 500%)
            velocity_norm = min(max(mention_velocity, 0), 500) / 5.0
            heat_score = velocity_norm * 0.6 + engagement_score * 0.4

            # Boost for influencer mentions
            if influencer_mentions > 0:
                heat_score *= (1 + 0.1 * min(influencer_mentions, 5))

            # Price data
            price_data = self._prices.get(code, {})

            # Classification
            dom_riser = price_data.get("is_rapid_riser", False)
            is_rapid_riser = dom_riser or (mention_velocity >= 200 and count_1h >= 3)
            first_seen = self._first_seen.get(code, now)
            is_new_entry = (now - first_seen) < WINDOW_6H and count_6h >= 2

            metrics = SymbolMetrics(
                code=code,
                symbol=self._symbols.get(code, f"{code}USDT"),
                mentions_1h=count_1h,
                mentions_6h=count_6h,
                mentions_24h=count_24h,
                mentions_prev_1h=count_prev_1h,
                total_likes=total_likes,
                total_shares=total_shares,
                total_comments=total_comments,
                avg_engagement=round(avg_engagement, 1),
                influencer_mentions=influencer_mentions,
                price=price_data.get("price"),
                price_change_24h=price_data.get("price_change_24h"),
                sparkline=price_data.get("sparkline", []),
                mention_velocity=round(mention_velocity, 1),
                engagement_score=round(engagement_score, 1),
                heat_score=round(heat_score, 1),
                is_rapid_riser=is_rapid_riser,
                is_new_entry=is_new_entry,
                first_seen=first_seen,
                last_seen=max(r.timestamp for r in records),
            )
            results.append(metrics)

        # Sort by heat score descending
        results.sort(key=lambda m: m.heat_score, reverse=True)
        return results

    def get_trending(self, limit: int = 30) -> list[dict]:
        """Get top N symbols by heat score as dicts."""
        metrics = self.compute_metrics()[:limit]
        return [asdict(m) for m in metrics]

    def get_rapid_risers(self) -> list[dict]:
        """Get symbols with explosive mention growth."""
        metrics = self.compute_metrics()
        risers = [asdict(m) for m in metrics if m.is_rapid_riser]
        return risers

    def get_new_entries(self) -> list[dict]:
        """Get recently surfaced symbols."""
        metrics = self.compute_metrics()
        new = [asdict(m) for m in metrics if m.is_new_entry]
        return new

    def get_symbol_detail(self, code: str) -> Optional[dict]:
        """Get detailed metrics for a specific symbol."""
        code = code.upper()
        metrics = self.compute_metrics()
        for m in metrics:
            if m.code == code:
                result = asdict(m)
                # Add mention timeline (hourly buckets for last 24h)
                result["mention_timeline"] = self._build_timeline(code)
                return result
        return None

    def _build_timeline(self, code: str) -> list[dict]:
        """Build hourly mention timeline for a symbol (last 24h)."""
        now = time.time()
        records = self._mentions.get(code, deque())
        # 24 hourly buckets
        buckets = []
        for i in range(24):
            bucket_start = now - (24 - i) * WINDOW_1H
            bucket_end = bucket_start + WINDOW_1H
            count = sum(
                1 for r in records
                if bucket_start <= r.timestamp < bucket_end
            )
            engagement = sum(
                r.like_count + r.share_count * 2 + r.comment_count * 3
                for r in records
                if bucket_start <= r.timestamp < bucket_end
            )
            buckets.append({
                "hour": i - 23,  # -23, -22, ..., 0 (current)
                "mentions": count,
                "engagement": engagement,
            })
        return buckets

    # ── State persistence ──────────────────────────────────────────────

    def save_state(self) -> None:
        """Persist current state to JSON for crash recovery."""
        try:
            state = {
                "saved_at": time.time(),
                "first_seen": dict(self._first_seen),
                "prices": dict(self._prices),
                "symbols": dict(self._symbols),
                "mentions": {},
            }
            for code, records in self._mentions.items():
                state["mentions"][code] = [
                    {
                        "timestamp": r.timestamp,
                        "like_count": r.like_count,
                        "share_count": r.share_count,
                        "comment_count": r.comment_count,
                        "creator_followers": r.creator_followers,
                        "creator_verified": r.creator_verified,
                        "post_id": r.post_id,
                    }
                    for r in records
                ]
            STATE_FILE.write_text(json.dumps(state, indent=2))
            log.debug(f"State saved: {len(self._mentions)} symbols")
        except Exception as e:
            log.error(f"Failed to save state: {e}")

    def load_state(self) -> bool:
        """Load state from JSON. Returns True if loaded."""
        if not STATE_FILE.exists():
            return False
        try:
            state = json.loads(STATE_FILE.read_text())
            self._first_seen = state.get("first_seen", {})
            self._prices = state.get("prices", {})
            self._symbols = state.get("symbols", {})
            for code, records in state.get("mentions", {}).items():
                for r in records:
                    self._mentions[code].append(MentionRecord(**r))
            # Prune stale data
            self._prune(time.time())
            log.info(
                f"State loaded: {len(self._mentions)} symbols, "
                f"saved at {state.get('saved_at', 0)}"
            )
            return True
        except Exception as e:
            log.error(f"Failed to load state: {e}")
            return False
