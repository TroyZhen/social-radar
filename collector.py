"""
Binance Square Feed Collector (Playwright DOM Scraping)
Uses a headless Chromium browser to load the Binance Square page
and extract symbol mentions, prices, and engagement data from the DOM.

Bypasses AWS WAF by running a real browser context.
"""

import time
import re
import random
import logging
from dataclasses import dataclass, field
from typing import Optional

from playwright.sync_api import sync_playwright, Browser, BrowserContext, Page

log = logging.getLogger(__name__)

SQUARE_URL = "https://www.binance.com/en/square"

# JavaScript to extract all data from the rendered DOM
EXTRACTION_JS = """
() => {
    const results = {
        trade_pairs: [],
        hashtags: [],
        post_cards: [],
        data_facts_section: [],
    };

    // ── 1. Extract trade pair links (symbol, price change, rapid riser) ──
    const seen_pairs = new Set();
    document.querySelectorAll('a[href*="/trade/"]').forEach(a => {
        const href = a.href;
        const match = href.match(/trade\\/([A-Z0-9]+)_([A-Z]+)\\?contentId=(.*)/);
        if (!match) return;

        const key = match[1] + '_' + match[3];
        if (seen_pairs.has(key)) return;
        seen_pairs.add(key);

        const text = a.textContent.trim();
        const priceMatch = text.match(/([+-]?[\\d.]+)%/);
        const isRapidRiser = text.includes('Rapid Riser');

        // Try to extract the raw price from the link text
        const priceValMatch = text.match(/([\\d,]+\\.?\\d*)(?=[+-])/);

        results.trade_pairs.push({
            code: match[1],
            quote: match[2],
            contentId: match[3],
            priceChange: priceMatch ? parseFloat(priceMatch[1]) : null,
            rawPrice: priceValMatch ? parseFloat(priceValMatch[1].replace(/,/g, '')) : null,
            isRapidRiser: isRapidRiser,
        });
    });

    // ── 2. Extract trending hashtags ──
    document.querySelectorAll('a[href*="/square/hashtag/"]').forEach(a => {
        const text = a.textContent.trim();
        const href = a.href;
        const viewsMatch = text.match(/([\\d,]+)\\s*views/i);
        const discussMatch = text.match(/([\\d,]+)\\s*Discussing/i);
        const hashMatch = href.match(/hashtag\\/(.+?)$/);

        results.hashtags.push({
            tag: hashMatch ? decodeURIComponent(hashMatch[1]) : '',
            views: viewsMatch ? parseInt(viewsMatch[1].replace(/,/g, '')) : 0,
            discussing: discussMatch ? parseInt(discussMatch[1].replace(/,/g, '')) : 0,
        });
    });

    // ── 3. Scrape individual post cards for engagement ──
    // Binance Square uses dynamic class names, so we look for
    // elements containing like/comment/share icons and counts
    const allText = document.body.innerText;

    // Find engagement patterns: look for elements with like counts
    document.querySelectorAll('[class*="css-"]').forEach(el => {
        const t = el.textContent.trim();
        // Match patterns like "123 Likes" or just numbers near engagement icons
        if (t.match(/^\\d+$/) && el.closest('a[href*="/trade/"]')) {
            // This is likely a count near a trade pair
        }
    });

    // ── 4. Extract "Data Insights" / "Highest Search Coins" section ──
    // Look for the curated data facts panel
    const dataFactsLinks = document.querySelectorAll('a[href*="content_data_facts"]');
    dataFactsLinks.forEach(a => {
        const text = a.textContent.trim();
        const href = a.href;
        const match = href.match(/trade\\/([A-Z0-9]+)_([A-Z]+)/);
        if (match) {
            const priceMatch = text.match(/([+-]?[\\d.]+)%/);
            results.data_facts_section.push({
                code: match[1],
                priceChange: priceMatch ? parseFloat(priceMatch[1]) : null,
                isRapidRiser: text.includes('Rapid Riser'),
                section: href.includes('highest_search') ? 'highest_search' :
                         href.includes('trade_now') ? 'trade_now' : 'other',
            });
        }
    });

    return results;
}
"""


@dataclass
class SymbolMention:
    """A single symbol mention extracted from a Binance Square post."""
    symbol: str          # e.g. "BTCUSDT"
    code: str            # e.g. "BTC"
    price: Optional[float] = None
    price_change_24h: Optional[float] = None
    sparkline: list = field(default_factory=list)
    like_count: int = 0
    share_count: int = 0
    comment_count: int = 0
    post_id: str = ""
    creator_name: str = ""
    creator_followers: int = 0
    creator_verified: bool = False
    timestamp: float = 0.0
    is_rapid_riser: bool = False
    source: str = "feed"  # feed | data_facts | hashtag


@dataclass
class TrendingHashtag:
    """A trending hashtag from Binance Square."""
    tag: str
    views: int = 0
    discussing: int = 0


@dataclass
class CollectorStats:
    """Health stats for the collector."""
    total_polls: int = 0
    total_posts_seen: int = 0
    total_mentions_extracted: int = 0
    null_responses: int = 0
    errors: int = 0
    last_poll_time: float = 0.0
    last_success_time: float = 0.0
    consecutive_failures: int = 0


class BinanceSquareCollector:
    """
    Uses Playwright to load the Binance Square page, scroll to load
    posts, and extract symbol mentions from the rendered DOM.
    """

    def __init__(self):
        self.stats = CollectorStats()
        self._playwright = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self._page: Optional[Page] = None
        self._trending_hashtags: list[TrendingHashtag] = []

    def start_browser(self) -> None:
        """Launch the headless browser and create a persistent context."""
        log.info("🚀 Launching headless Chromium...")
        self._playwright = sync_playwright().start()
        self._browser = self._playwright.chromium.launch(headless=True)
        self._context = self._browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/130.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1440, "height": 900},
        )
        self._page = self._context.new_page()
        log.info("✅ Browser ready")

    def stop_browser(self) -> None:
        """Shut down the browser."""
        try:
            if self._browser:
                self._browser.close()
            if self._playwright:
                self._playwright.stop()
        except Exception:
            pass
        log.info("Browser stopped")

    def poll(self) -> list[SymbolMention]:
        """
        Run one collection cycle:
        1. Navigate to Binance Square
        2. Wait for content to render
        3. Scroll down to load more posts
        4. Extract all symbol mentions from the DOM
        """
        self.stats.total_polls += 1
        self.stats.last_poll_time = time.time()

        if not self._page:
            self.start_browser()

        try:
            # Navigate (or refresh)
            log.info("Loading Binance Square...")
            self._page.goto(
                SQUARE_URL,
                wait_until="domcontentloaded",
                timeout=45000,
            )
            # Wait for trade pair links to appear (content rendered)
            try:
                self._page.wait_for_selector(
                    'a[href*="/trade/"]',
                    timeout=15000,
                )
            except Exception:
                log.warning("Trade links not found, waiting extra time...")
            self._page.wait_for_timeout(4000)

            # Scroll down to load more feed items
            for _ in range(3):
                self._page.evaluate("window.scrollBy(0, window.innerHeight)")
                self._page.wait_for_timeout(1500)

            # Scroll back to top (to capture data facts section)
            self._page.evaluate("window.scrollTo(0, 0)")
            self._page.wait_for_timeout(500)

            # Execute DOM extraction
            raw_data = self._page.evaluate(EXTRACTION_JS)

            if not raw_data:
                self.stats.null_responses += 1
                self.stats.consecutive_failures += 1
                log.warning("DOM extraction returned null")
                return []

            # Process extracted data into SymbolMentions
            mentions = self._process_extraction(raw_data)

            if mentions:
                self.stats.last_success_time = time.time()
                self.stats.consecutive_failures = 0
                self.stats.total_mentions_extracted += len(mentions)
                self.stats.total_posts_seen += len(raw_data.get("trade_pairs", []))
                log.info(
                    f"Sweep complete: {len(mentions)} mentions, "
                    f"{len(raw_data.get('hashtags', []))} hashtags"
                )
            else:
                self.stats.consecutive_failures += 1
                log.warning("No mentions extracted from DOM")

            # Store trending hashtags
            self._trending_hashtags = [
                TrendingHashtag(
                    tag=h.get("tag", ""),
                    views=h.get("views", 0),
                    discussing=h.get("discussing", 0),
                )
                for h in raw_data.get("hashtags", [])
            ]

            return mentions

        except Exception as e:
            self.stats.errors += 1
            self.stats.consecutive_failures += 1
            log.error(f"Poll error: {e}", exc_info=True)

            # Try restarting browser on repeated failures
            if self.stats.consecutive_failures >= 3:
                log.warning("Restarting browser after 3 consecutive failures...")
                self.stop_browser()
                self.start_browser()

            return []

    def _process_extraction(self, raw: dict) -> list[SymbolMention]:
        """Convert raw DOM extraction data into SymbolMention objects."""
        now = time.time()
        mentions = []
        seen_codes = set()

        # Process trade pair links from posts
        for tp in raw.get("trade_pairs", []):
            code = tp.get("code", "").upper()
            if not code:
                continue

            content_id = tp.get("contentId", "")
            # Skip data_facts entries here (handled separately)
            if content_id.startswith("content_data_facts"):
                continue

            if code not in seen_codes:
                seen_codes.add(code)

            mentions.append(SymbolMention(
                symbol=f"{code}{tp.get('quote', 'USDT')}",
                code=code,
                price=tp.get("rawPrice"),
                price_change_24h=tp.get("priceChange"),
                post_id=content_id,
                is_rapid_riser=tp.get("isRapidRiser", False),
                timestamp=now,
                source="feed",
            ))

        # Process data facts section (curated by Binance - highest search coins)
        for df in raw.get("data_facts_section", []):
            code = df.get("code", "").upper()
            if not code:
                continue

            mentions.append(SymbolMention(
                symbol=f"{code}USDT",
                code=code,
                price_change_24h=df.get("priceChange"),
                is_rapid_riser=df.get("isRapidRiser", False),
                timestamp=now,
                source="data_facts",
                # Higher base engagement for featured symbols
                like_count=100 if df.get("section") == "highest_search" else 10,
            ))

        return mentions

    def get_trending_hashtags(self) -> list[dict]:
        """Return the latest trending hashtags."""
        return [
            {"tag": h.tag, "views": h.views, "discussing": h.discussing}
            for h in self._trending_hashtags
        ]

    def get_backoff_seconds(self) -> float:
        """Polling interval with exponential backoff."""
        base_interval = 90.0
        if self.stats.consecutive_failures == 0:
            return base_interval + random.uniform(-10, 10)
        backoff = min(
            base_interval * (2 ** self.stats.consecutive_failures),
            600.0,
        )
        return backoff + random.uniform(0, 15)
