# ai-wire

[English](README.md) | [简体中文](README.zh-CN.md)

**A portable, zero-dependency Agent Skill for catching latency-sensitive overseas AI breaking news across the full AI value chain before A-share / HK trading sessions.**

`ai-wire` connects your AI coding/research agent (Antigravity, Claude Code, Codex, etc.) directly to Tier-1 overseas primary news feeds (Reuters, Bloomberg, FT, WSJ, The Information, Nikkei Asia, DigiTimes, TechCrunch, Yahoo Finance) and cross-checks them against real-time Chinese 7x24 financial wires (CLS Telegraph, WallstreetCN, Sina Finance, EastMoney) — eliminating the 30–60 minute translation lag that often costs traders key market moves.

---

## Key Features

- **Full AI Value Chain Coverage** (with balanced per-segment quotas so chip headlines never crowd out model/app catalysts):
  - **Upstream (Chips & Compute)**: Nvidia, Huawei Ascend, TSMC, SMIC, ASML, Broadcom ASIC, HBM/CoWoS, US export controls, hyperscaler Capex (Tencent, Alibaba, ByteDance, Microsoft, Meta, Google).
  - **Midstream (Foundation Models)**: OpenAI, Anthropic (Claude), Google Gemini, DeepSeek, Qwen, ByteDance Doubao/Seedance, xAI Grok, Zhipu, MiniMax, Kimi — launches, price wars, open-source shocks, mega-rounds & IPOs.
  - **Downstream (AI Apps, Edge & Robotics)**: AI Agents, coding/enterprise SaaS (Palantir, Copilot, Cursor), AI advertising (AppLovin), multimodal video, Apple Intelligence / AI glasses, humanoid robotics & autonomous driving (Tesla Optimus, Waymo, Unitree).
- **Three Trading-Session Presets**:
  - `premarket` (16h lookback): Overnight US close + overnight/early-morning exclusives + 11-ticker US AI/semiconductor/China-tech market pulse.
  - `midday` (4h lookback, ultra-fast): Designed for the A-share/HK midday break (`11:30–13:00 CST`) to catch morning overseas scoops (using an `8h` Google News query window paired with strict local `4h` filtering to avoid short-window indexing drops) and deliver a clear go/no-go verdict before the `13:00` afternoon open.
  - `postmarket` (6h lookback): Afternoon catalysts + timeline linking across the day's pre-market/midday developments, confirmations, and denials.
- **Anti-429 Resilience & Multi-Layer Fallback**:
  - **Direct T1/T2 Publisher RSS**: Connects directly to 9 official feeds (Bloomberg Tech, FT Tech, WSJ Tech, SCMP Tech, CNBC Tech, TechCrunch AI, The Verge AI, EE Times, Tom's Hardware) to bypass Google News indexing lag and single-point dependency.
  - **Google News Pacing, Retry & Auto-Failover**: Caps Google News at 2 concurrent paced requests with randomized stagger, retries up to 3 times with exponential backoff on HTTP 429 (with a circuit breaker on consecutive 429s), and automatically fails over per query to Bing News RSS (`fallback_bing_query`). Any remaining gap is surfaced in `meta.degraded_sources` (`needs_web_fallback: true`) for targeted agent web-search recovery.
- **Deterministic Information-Gap Detection**: Concurrently fetches overseas primary feeds and Chinese 7x24 live wires in a single run, letting the LLM compare exact Beijing timestamps (`🔴 High Gap` / `🟡 Partial` / `🟢 Priced In`).
- **Escalation-Aware Incremental Deduplication**: Two-phase seen-cache prevents cross-session repeats while automatically flagging official denials/rebuttals (`[⚠️ Official Response/Denial]`) and second-source T1 corroborations (`[🔄 Multi-Source Update]`).
- **Self-Updating Supply-Chain Mapping & Zero-Cost IPO Watcher**: Enforces two-tier entity-conserving mapping (*Direct Hits* from the article + *Sector Ripple*) and includes a TTL-cached CN/HK/US ticker checker (never blocks `midday`) to catch newly listed AI unicorns, dismiss namesake false positives, and incrementally update `industry_map.md`.
- **Zero External Dependencies & Cross-Platform Portable**: Pure Python 3.10+ standard library (no `pip install`). Self-contained inside `.agents/skills/ai-wire/`.

---

## Directory Structure

```text
ai-wire/
├── .agents/skills/ai-wire/       # Self-contained, portable Agent Skill
│   ├── SKILL.md                  # Platform-agnostic Agent Skill runbook
│   ├── resources/
│   │   └── watchlist.json        # Customizable queries, entities, unlisted IPO watchlist & proxy
│   ├── references/
│   │   ├── scoring_rubric.md     # P0/P1/Noise rubric & information-gap rules
│   │   └── industry_map.md       # A-share / HK / US AI supply-chain & sub-brand mapping
│   └── scripts/
│       ├── fetch_intel.py        # Concurrent overseas + domestic 7x24 fetcher
│       ├── check_ipo.py          # Free CN/HK/US IPO checker with 7-day TTL cache & dismissal
│       └── mark_seen.py          # Two-phase seen-state committer (7-day retention)
├── README.md
├── README.zh-CN.md
├── LICENSE                       # MIT License
└── .gitignore
```

Daily briefings are automatically appended to `reports/YYYY-MM-DD.md` in your current working directory (ignored by Git by default).

---

## Quick Start

### 1. Prerequisites
- Python 3.10+ (standard library only, no `pip install` needed).
- Outbound access to overseas news RSS endpoints (automatically respects `HTTP_PROXY`/`HTTPS_PROXY`, Windows system proxy, or TUN mode; optional `"proxy"` field in `watchlist.json`).
- *(Optional)* Set environment variable `FINNHUB_API_KEY` to enable Finnhub real-time company news as an additional source.

### 2. Use with Your AI Agent
Open a fresh daily conversation in this workspace and prompt:
- **Pre-market**: `"盘前"` / `"Run pre-market ai-wire briefing"`
- **Midday break (`11:30–13:00 CST`)**: `"午盘"` / `"Run midday ai-wire check"`
- **Post-market**: `"盘后"` / `"Run post-market ai-wire recap"`

### 3. Porting to Claude Code or Codex
Copy the entire `.agents/skills/ai-wire/` folder — no code changes required:
- **Claude Code**: copy to `.claude/skills/ai-wire/` (project) or `~/.claude/skills/ai-wire/` (global).
- **Codex**: copy to `.agents/skills/ai-wire/` (project) or `~/.codex/skills/ai-wire/` (global).
- **Antigravity**: already located at `.agents/skills/ai-wire/`.

### 4. Standalone CLI Usage (Optional)
```bash
# Pre-market scan (16h + US market pulse)
python .agents/skills/ai-wire/scripts/fetch_intel.py --mode premarket

# Midday break ultra-fast scan (4h)
python .agents/skills/ai-wire/scripts/fetch_intel.py --mode midday

# Custom lookback window without skipping seen items
python .agents/skills/ai-wire/scripts/fetch_intel.py --mode midday --hours 2 --ignore-seen

# Commit fetched items to seen cache / reset cache
python .agents/skills/ai-wire/scripts/mark_seen.py
python .agents/skills/ai-wire/scripts/mark_seen.py --reset

# On-demand CN/HK/US ticker lookup / force IPO watchlist scan / dismiss namesake false positive
python .agents/skills/ai-wire/scripts/check_ipo.py --lookup "Anthropic"
python .agents/skills/ai-wire/scripts/check_ipo.py --check-watchlist --force
python .agents/skills/ai-wire/scripts/check_ipo.py --dismiss "智元机器人" "01392.HK"
```

---

## Customization

Edit `.agents/skills/ai-wire/resources/watchlist.json` (or place a project-specific override at `config/watchlist.json`) to add/remove:
- Companies, chips, models, and app entities (`core_entities`, `high_signal_keywords`)
- Unlisted AI unicorns to monitor for new IPOs and cache TTL settings (`unlisted_watchlist`, `ipo_check_settings`)
- Targeted Google News queries, per-query Bing fallback queries, and direct RSS feeds (`google_news_queries`, `fallback_bing_query`, `direct_rss_feeds`)
- Per-mode concurrency, retry, and stagger settings (`mode_defaults`: `gnews_max_concurrency`, `gnews_retries`, `gnews_stagger_range`)
- Low-signal publisher blacklists (`noise_publisher_blacklist`)
- Explicit proxy URL (`proxy`)

---

## Disclaimer

This tool is for information aggregation and research workflow automation only and does **not** constitute investment advice.

## License

Released under the [MIT License](LICENSE).
