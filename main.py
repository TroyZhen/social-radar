"""
Binance Square Social Monitor — Main Orchestrator
Runs the Playwright-based collector → analyzer pipeline on a background
thread and serves the web dashboard via Flask.
"""

import time
import threading
import logging
from pathlib import Path

from flask import Flask, jsonify, send_from_directory

from collector import BinanceSquareCollector
from analyzer import TrendAnalyzer

# ── Logging ────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s │ %(levelname)-7s │ %(name)s │ %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("social-monitor")

# ── App setup ──────────────────────────────────────────────────────────
STATIC_DIR = Path(__file__).parent / "static"
app = Flask(__name__, static_folder=str(STATIC_DIR))

collector = BinanceSquareCollector()
analyzer = TrendAnalyzer()

# Pipeline state
pipeline_state = {
    "started_at": time.time(),
    "cycles": 0,
    "running": False,
}


# ── Background pipeline ───────────────────────────────────────────────

def pipeline_loop():
    """Main polling loop — runs in a background thread."""
    pipeline_state["running"] = True
    log.info("🚀 Pipeline starting...")

    # Load persisted state if available
    if analyzer.load_state():
        log.info("📂 Resumed from saved state")

    # Start the headless browser
    collector.start_browser()

    while pipeline_state["running"]:
        try:
            # Poll Binance Square via DOM scraping
            mentions = collector.poll()

            if mentions:
                # Ingest into analyzer
                analyzer.ingest(mentions)
                # Save state after each successful cycle
                analyzer.save_state()

            pipeline_state["cycles"] += 1

            # Log summary
            metrics = analyzer.compute_metrics()
            top_3 = ", ".join(
                f"{m.code}({m.heat_score})"
                for m in metrics[:3]
            ) or "—"

            hashtags = collector.get_trending_hashtags()
            hashtag_str = ", ".join(f"#{h['tag'][:20]}" for h in hashtags[:3]) or "—"

            log.info(
                f"Cycle #{pipeline_state['cycles']} | "
                f"Mentions: {len(mentions)} | "
                f"Symbols: {len(metrics)} | "
                f"Top: {top_3} | "
                f"Hashtags: {hashtag_str}"
            )

        except Exception as e:
            log.error(f"Pipeline error: {e}", exc_info=True)

        # Wait before next poll (with backoff)
        wait = collector.get_backoff_seconds()
        log.debug(f"Next poll in {wait:.0f}s")
        time.sleep(wait)


# ── Web routes ─────────────────────────────────────────────────────────

@app.route("/")
def index():
    return send_from_directory(STATIC_DIR, "index.html")


@app.route("/api/trending")
def api_trending():
    """Top 30 symbols by heat score."""
    data = analyzer.get_trending(limit=30)
    return jsonify({
        "symbols": data,
        "updated_at": collector.stats.last_success_time,
        "cycle": pipeline_state["cycles"],
    })


@app.route("/api/risers")
def api_risers():
    """Symbols with explosive mention growth (>200% velocity)."""
    data = analyzer.get_rapid_risers()
    return jsonify({"risers": data})


@app.route("/api/new")
def api_new_entries():
    """Recently surfaced symbols (first seen in last 6h)."""
    data = analyzer.get_new_entries()
    return jsonify({"new_entries": data})


@app.route("/api/hashtags")
def api_hashtags():
    """Trending hashtags from Binance Square."""
    data = collector.get_trending_hashtags()
    return jsonify({"hashtags": data})


@app.route("/api/symbol/<code>")
def api_symbol_detail(code):
    """Detailed metrics for a specific symbol."""
    data = analyzer.get_symbol_detail(code)
    if data is None:
        return jsonify({"error": "Symbol not found"}), 404
    return jsonify(data)


@app.route("/api/stats")
def api_stats():
    """Pipeline health and stats."""
    now = time.time()
    return jsonify({
        "uptime_seconds": round(now - pipeline_state["started_at"]),
        "cycles_completed": pipeline_state["cycles"],
        "pipeline_running": pipeline_state["running"],
        "collector": {
            "total_polls": collector.stats.total_polls,
            "total_posts_seen": collector.stats.total_posts_seen,
            "total_mentions_extracted": collector.stats.total_mentions_extracted,
            "null_responses": collector.stats.null_responses,
            "errors": collector.stats.errors,
            "last_poll_time": collector.stats.last_poll_time,
            "last_success_time": collector.stats.last_success_time,
            "consecutive_failures": collector.stats.consecutive_failures,
        },
        "symbols_tracked": len(analyzer._mentions),
    })


# ── Entry point ────────────────────────────────────────────────────────

if __name__ == "__main__":
    # Start background pipeline thread
    pipeline_thread = threading.Thread(target=pipeline_loop, daemon=True)
    pipeline_thread.start()

    log.info("🌐 Dashboard: http://localhost:5050")
    app.run(host="0.0.0.0", port=5050, debug=False)
