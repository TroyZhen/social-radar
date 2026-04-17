# 📡 Social Radar — Binance Square Hot Symbol Tracker

Real-time social intelligence from Binance Square. Tracks trending crypto symbols by scraping mention velocity, engagement, and price action data.

![Python](https://img.shields.io/badge/Python-3.9+-blue) ![Flask](https://img.shields.io/badge/Flask-3.x-green) ![Playwright](https://img.shields.io/badge/Playwright-1.x-orange)

## Features

- **Heat Leaderboard** — Ranks symbols by a composite Social Heat Score based on mention velocity (60%) and engagement growth (40%)
- **Rapid Riser Detection** — Surfaces symbols with explosive mention growth (>200% velocity) or flagged by Binance as "Highest Search Coins"
- **New Entry Tracking** — Identifies symbols that first appeared in the last 6 hours
- **Trending Hashtags** — Captures Binance Square's trending topics with view/discussion counts
- **Dark Mode Dashboard** — Glassmorphism UI with auto-refresh, heat bars, and sparkline charts

## Architecture

```
Playwright Browser ──▶ DOM Scraper ──▶ Trend Analyzer ──▶ Flask API ──▶ Dashboard
(headless Chromium)    (collector.py)   (analyzer.py)     (main.py)    (index.html)
```

Uses **Playwright headless Chromium** to bypass Binance's AWS WAF protection. Extracts trade pair links, price changes, and rapid riser flags directly from the rendered DOM.

## Quick Start

```bash
pip install flask requests playwright
python -m playwright install chromium
python main.py
# Dashboard → http://localhost:5050
```

## API Endpoints

| Endpoint | Description |
|----------|-------------|
| `GET /api/trending` | Top 30 symbols by heat score |
| `GET /api/risers` | Symbols with explosive mention velocity |
| `GET /api/new` | Recently surfaced symbols |
| `GET /api/hashtags` | Trending topics from Binance Square |
| `GET /api/symbol/<code>` | Detailed metrics for a specific symbol |
| `GET /api/stats` | Pipeline health and collector stats |

## How It Works

1. **Collector** loads `binance.com/en/square` in headless Chromium every ~90 seconds
2. Extracts trade pair links (`/trade/BTC_USDT`), price changes, and "Rapid Riser" tags from the DOM
3. **Analyzer** ingests mentions into rolling 1h/6h/24h windows
4. Computes `Heat Score = mention_velocity_norm × 0.6 + engagement_score × 0.4`
5. Classifies symbols as Rapid Risers (>200% velocity) or New Entries (first seen <6h)
6. **Dashboard** auto-refreshes every 30s via REST API

## License

MIT
