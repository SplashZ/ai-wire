#!/usr/bin/env python3
"""
ai-wire: Fetch overseas primary breaking news across the full AI value chain
(Upstream Chips/Compute, Midstream Foundation Models, Downstream AI Apps/Agents/
Edge/Robotics) alongside domestic 7x24 fast-wire snapshots.

Standard-library-only (Python 3.11+). Reads state/seen_cache.json without
mutating it (two-phase commit via mark_seen.py).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import email.utils
import hashlib
import html
import json
import os
import random
import re
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Allow importing sibling helper scripts regardless of current working directory
_SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)

try:
    import check_ipo  # type: ignore
except Exception:
    check_ipo = None  # type: ignore

# Ensure UTF-8 stdout/stderr on Windows PowerShell
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

BJT = timezone(timedelta(hours=8))
UTC = timezone.utc

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

STOPWORDS = {
    "the", "a", "an", "to", "of", "in", "on", "for", "and", "or", "as", "at",
    "by", "with", "from", "is", "are", "was", "were", "be", "been", "being",
    "its", "it", "that", "this", "will", "would", "could", "should", "may",
    "might", "over", "into", "after", "amid", "says", "say", "said", "report",
    "reports", "new", "more", "than", "about", "up", "down", "out", "us",
}

BROAD_AI_RELEVANCE = {
    # Upstream compute/chips
    "chip", "chips", "semiconductor", "semiconductors", "gpu", "gpus", "npu",
    "asic", "foundry", "wafer", "lithography", "fab", "datacenter",
    "data center", "server", "servers", "compute", "hbm", "dram", "nand",
    "cowos", "packaging", "export", "tariff", "tariffs", "sanction", "sanctions",
    "capex", "hyperscaler", "cloud",
    # Midstream foundation models
    "ai", "artificial intelligence", "llm", "llms", "model", "models",
    "reasoning", "multimodal", "inference", "training", "chatbot", "open-source",
    "open source", "foundation model", "generative", "openai", "anthropic",
    "claude", "gemini", "deepseek", "qwen", "grok", "sora", "llama",
    # Downstream apps / agents / edge / robotics
    "agent", "agents", "agentic", "copilot", "coding", "saas", "arr",
    "monetization", "advertising", "video generation", "glasses", "wearable",
    "robotics", "robot", "humanoid", "optimus", "robotaxi", "autonomous", "fsd",
}

CHINA_DOMESTIC_MARKERS = {
    "china", "chinese", "beijing", "shanghai", "huawei", "ascend", "hisilicon",
    "cambricon", "hygon", "smic", "cxmt", "ymtc", "biren", "moore threads",
    "enflame", "kunlunxin", "tencent", "alibaba", "bytedance", "baidu",
    "deepseek", "qwen", "doubao", "seedance", "zhipu", "minimax", "kimi",
    "unitree", "domestic", "homegrown", "local rival", "local chip",
}


def get_skill_dir() -> Path:
    # scripts/ -> ai-wire/ (portable across Antigravity, Claude Code, Codex)
    return Path(__file__).resolve().parents[1]


def resolve_config_path(skill_dir: Path, explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    cwd_override = Path.cwd() / "config" / "watchlist.json"
    if cwd_override.exists():
        try:
            probe = json.loads(cwd_override.read_text(encoding="utf-8"))
            if isinstance(probe, dict) and "mode_defaults" in probe:
                return cwd_override
        except Exception:
            pass
    return skill_dir / "resources" / "watchlist.json"


def enrich_config_with_unlisted_watchlist(cfg: dict[str, Any]) -> None:
    """
    Merge aliases from `unlisted_watchlist` into core_entities, segment_keywords,
    and domestic_filter_keywords so unlisted AI unicorns are maintained in one
    single place and never drift out of sync across keyword tables.
    """
    entries = cfg.get("unlisted_watchlist") or []
    if not entries:
        return

    core_list: list[str] = cfg.setdefault("core_entities", [])
    core_lower = {x.lower() for x in core_list}

    seg_map: dict[str, list[str]] = cfg.setdefault("segment_keywords", {})
    dom_list: list[str] = cfg.setdefault("domestic_filter_keywords", [])
    dom_lower = {x.lower() for x in dom_list}

    for entry in entries:
        name = str(entry.get("name") or "").strip()
        aliases = [str(a).strip() for a in (entry.get("aliases") or []) if str(a).strip()]
        segment = str(entry.get("segment") or "").strip()
        all_terms = ([name] if name else []) + aliases

        seg_bucket = seg_map.setdefault(segment, []) if segment else None
        seg_lower = {x.lower() for x in seg_bucket} if seg_bucket is not None else set()

        for term in all_terms:
            tl = term.lower()
            if term.isascii():
                if tl not in core_lower:
                    core_list.append(tl)
                    core_lower.add(tl)
                if seg_bucket is not None and tl not in seg_lower:
                    seg_bucket.append(tl)
                    seg_lower.add(tl)
            else:
                if tl not in dom_lower:
                    dom_list.append(term)
                    dom_lower.add(tl)


def resolve_state_dir(skill_dir: Path, explicit: str | None) -> Path:
    if explicit:
        target = Path(explicit).expanduser().resolve()
        target.mkdir(parents=True, exist_ok=True)
        return target
    preferred = skill_dir / "state"
    try:
        preferred.mkdir(parents=True, exist_ok=True)
        probe = preferred / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return preferred
    except OSError:
        fallback = Path.cwd() / ".ai-wire-state"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def build_opener(proxy_url: str | None) -> urllib.request.OpenerDirector:
    handlers: list[Any] = []
    if proxy_url:
        handlers.append(
            urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
        )
    else:
        handlers.append(urllib.request.ProxyHandler())
    ctx = ssl.create_default_context()
    handlers.append(urllib.request.HTTPSHandler(context=ctx))
    return urllib.request.build_opener(*handlers)


def http_get(
    opener: urllib.request.OpenerDirector,
    url: str,
    timeout: float,
    extra_headers: dict[str, str] | None = None,
) -> bytes:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/rss+xml, application/xml, application/json, text/xml, */*",
        "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8",
    }
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    with opener.open(req, timeout=timeout) as resp:
        return resp.read()


def clean_html(text: str) -> str:
    if not text:
        return ""
    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def parse_datetime_any(
    raw: str | int | float | None,
    default_tz: timezone = UTC,
) -> datetime | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, (int, float)):
        ts = float(raw)
        if ts > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=UTC)
        except (ValueError, OSError):
            return None

    s = str(raw).strip()
    if not s:
        return None

    if re.fullmatch(r"\d{10,13}", s):
        return parse_datetime_any(int(s))

    try:
        dt = email.utils.parsedate_to_datetime(s)
        if dt is not None:
            return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=default_tz).astimezone(UTC)
    except (TypeError, ValueError):
        pass

    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z?", s)
    if m:
        y, mo, d, h, mi, se = map(int, m.groups())
        return datetime(y, mo, d, h, mi, se, tzinfo=UTC)

    try:
        iso = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is not None:
            return dt.astimezone(UTC)
        return dt.replace(tzinfo=default_tz).astimezone(UTC)
    except ValueError:
        pass

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=default_tz).astimezone(UTC)
        except ValueError:
            continue

    return None


def strip_publisher_suffix(title: str, publisher: str) -> str:
    t = clean_html(title)
    if not t:
        return ""
    if publisher:
        for sep in (" - ", " | ", " — ", " – "):
            suffix = sep + publisher
            if t.lower().endswith(suffix.lower()):
                t = t[: -len(suffix)].strip()
                break
    m = re.match(r"^(.*)\s+-\s+([A-Za-z0-9\.\'\s&]{2,35})$", t)
    if m and len(m.group(1)) >= 25:
        t = m.group(1).strip()
    return t


def normalize_tokens(text: str) -> set[str]:
    lowered = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", text.lower())
    tokens = [tok for tok in lowered.split() if len(tok) >= 2 and tok not in STOPWORDS]
    return set(tokens)


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a & b)
    if inter == 0:
        return 0.0
    return inter / len(a | b)


def make_item_id(title: str, publisher: str) -> str:
    norm = " ".join(sorted(normalize_tokens(title)))
    raw = f"{publisher.lower().strip()}|{norm}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def extract_bing_real_url(link: str) -> str:
    if "bing.com/news/apiclick" not in link:
        return link
    parsed = urllib.parse.urlparse(link)
    qs = urllib.parse.parse_qs(parsed.query)
    if "url" in qs and qs["url"]:
        return qs["url"][0]
    return link


def infer_publisher_from_url(url: str) -> str:
    try:
        host = urllib.parse.urlparse(url).netloc.lower()
    except ValueError:
        return ""
    host = re.sub(r"^www\.", "", host)
    mapping = {
        "reuters.com": "Reuters",
        "bloomberg.com": "Bloomberg",
        "ft.com": "Financial Times",
        "wsj.com": "WSJ",
        "theinformation.com": "The Information",
        "asia.nikkei.com": "Nikkei Asia",
        "nikkei.com": "Nikkei",
        "digitimes.com": "DigiTimes",
        "scmp.com": "SCMP",
        "trendforce.com": "TrendForce",
        "cnbc.com": "CNBC",
        "techcrunch.com": "TechCrunch",
        "theverge.com": "The Verge",
        "wired.com": "Wired",
        "tomshardware.com": "Tom's Hardware",
        "semianalysis.com": "SemiAnalysis",
        "finance.yahoo.com": "Yahoo Finance",
        "barrons.com": "Barron's",
        "marketwatch.com": "MarketWatch",
        "semafor.com": "Semafor",
        "caixinglobal.com": "Caixin",
    }
    for dom, name in mapping.items():
        if host == dom or host.endswith("." + dom):
            return name
    return host


def parse_rss_or_atom(
    xml_bytes: bytes,
    default_publisher: str,
    channel_tag: str,
    is_bing: bool = False,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    root = ET.fromstring(xml_bytes)

    rss_items = root.findall(".//item")
    if rss_items:
        for el in rss_items:
            raw_title = (el.findtext("title") or "").strip()
            link = (el.findtext("link") or "").strip()
            if is_bing:
                link = extract_bing_real_url(link)
            pub_raw = (
                el.findtext("pubDate")
                or el.findtext("{http://purl.org/dc/elements/1.1/}date")
                or ""
            )
            desc = clean_html(el.findtext("description") or "")
            source_el = el.find("source")
            publisher = ""
            if source_el is not None and source_el.text:
                publisher = source_el.text.strip()
            if not publisher:
                for child in el:
                    if child.tag.lower().endswith("source") and child.text:
                        publisher = child.text.strip()
                        break
            if not publisher:
                publisher = default_publisher or infer_publisher_from_url(link)

            title = strip_publisher_suffix(raw_title, publisher)
            if not title:
                continue
            dt = parse_datetime_any(pub_raw)
            items.append(
                {
                    "title": title,
                    "url": link,
                    "publisher": publisher,
                    "published_utc": dt,
                    "snippet": desc[:260] if desc and desc.lower() != title.lower() else "",
                    "feed_channel": channel_tag,
                }
            )
        return items

    atom_ns = "{http://www.w3.org/2005/Atom}"
    for entry in root.findall(f".//{atom_ns}entry"):
        raw_title = (entry.findtext(f"{atom_ns}title") or "").strip()
        link = ""
        link_el = entry.find(f"{atom_ns}link")
        if link_el is not None:
            link = link_el.attrib.get("href", "").strip()
        pub_raw = (
            entry.findtext(f"{atom_ns}published")
            or entry.findtext(f"{atom_ns}updated")
            or ""
        )
        desc = clean_html(
            entry.findtext(f"{atom_ns}summary")
            or entry.findtext(f"{atom_ns}content")
            or ""
        )
        publisher = default_publisher or infer_publisher_from_url(link)
        title = strip_publisher_suffix(raw_title, publisher)
        if not title:
            continue
        items.append(
            {
                "title": title,
                "url": link,
                "publisher": publisher,
                "published_utc": parse_datetime_any(pub_raw),
                "snippet": desc[:260],
                "feed_channel": channel_tag,
            }
        )
    return items


# ---- Individual Source Fetchers ----


def fetch_google_news(
    opener: urllib.request.OpenerDirector,
    q_cfg: dict[str, Any],
    when_token: str,
    timeout: float,
    gnews_sem: threading.Semaphore | None = None,
    pace_lock: threading.Lock | None = None,
    pace_state: dict[str, Any] | None = None,
    stagger_range: tuple[float, float] = (0.4, 0.9),
    max_retries: int = 3,
    backoff_base_sec: float = 2.0,
    hours: int = 6,
) -> tuple[str, list[dict[str, Any]], str | None, dict[str, Any] | None]:
    name = f"gnews:{q_cfg['name']}"
    query_str = f"{q_cfg['query']} when:{when_token}"
    url = (
        "https://news.google.com/rss/search?"
        + urllib.parse.urlencode(
            {"q": query_str, "hl": "en-US", "gl": "US", "ceid": "US:en"}
        )
    )
    fallback_bing_q = str(q_cfg.get("fallback_bing_query") or "").strip()

    def _pace_before_request() -> None:
        if pace_lock is None or pace_state is None:
            return
        low, high = stagger_range
        if high <= 0:
            return
        with pace_lock:
            now_mono = time.monotonic()
            next_allowed = float(pace_state.get("next_allowed", 0.0))
            wait_s = max(0.0, next_allowed - now_mono)
            gap = random.uniform(low, high)
            pace_state["next_allowed"] = max(now_mono, next_allowed) + gap
        if wait_s > 0:
            time.sleep(wait_s)

    def _is_circuit_open() -> bool:
        if pace_lock is None or pace_state is None:
            return False
        with pace_lock:
            return int(pace_state.get("exhausted_429", 0)) >= 2

    def _record_429_exhausted() -> None:
        if pace_lock is None or pace_state is None:
            return
        with pace_lock:
            pace_state["exhausted_429"] = int(pace_state.get("exhausted_429", 0)) + 1

    last_err: str | None = None
    hit_429 = False
    attempts_used = 0

    for attempt in range(max_retries + 1):
        attempts_used = attempt + 1
        try:
            if gnews_sem is not None:
                with gnews_sem:
                    _pace_before_request()
                    data = http_get(opener, url, timeout)
            else:
                _pace_before_request()
                data = http_get(opener, url, timeout)
            items = parse_rss_or_atom(data, "", name)
            degraded = None
            if attempt > 0:
                degraded = {
                    "source": name,
                    "status": "recovered_on_retry",
                    "attempts": attempts_used,
                    "items": len(items),
                    "needs_web_fallback": False,
                }
            return name, items, None, degraded
        except urllib.error.HTTPError as exc:
            last_err = str(exc)
            if exc.code == 429:
                hit_429 = True
                if attempt < max_retries and not _is_circuit_open():
                    retry_after_raw = exc.headers.get("Retry-After") if exc.headers else None
                    sleep_s = backoff_base_sec * (2 ** attempt) + random.uniform(0.2, 0.7)
                    if retry_after_raw:
                        try:
                            sleep_s = min(8.0, max(1.0, float(retry_after_raw)))
                        except ValueError:
                            pass
                    sleep_s = min(6.0 if max_retries <= 1 else 8.0, sleep_s)
                    time.sleep(sleep_s)
                    continue
                _record_429_exhausted()
            break
        except Exception as exc:
            last_err = str(exc)
            if attempt < max_retries and "timed out" in last_err.lower():
                time.sleep(min(2.0, backoff_base_sec * 0.5))
                continue
            break

    # Automatic fallback to Bing News RSS when Google News fails (e.g. 429 exhausted)
    if fallback_bing_q:
        bing_cfg = {"name": q_cfg["name"], "query": fallback_bing_q}
        _, bing_items, bing_err = fetch_bing_news(opener, bing_cfg, timeout, hours=hours)
        if not bing_err and bing_items:
            degraded = {
                "source": name,
                "status": "fallback_bing",
                "gnews_error": (last_err or "")[:120],
                "attempts": attempts_used,
                "fallback_items": len(bing_items),
                "needs_web_fallback": False,
            }
            return name, bing_items, None, degraded
        degraded = {
            "source": name,
            "status": "failed_after_fallback",
            "gnews_error": (last_err or "")[:120],
            "bing_error": (bing_err or "0 items")[:120],
            "attempts": attempts_used,
            "fallback_items": 0,
            "needs_web_fallback": True,
        }
        return name, [], f"{last_err} | bing_fallback: {bing_err or '0 items'}", degraded

    degraded = {
        "source": name,
        "status": "failed_429" if hit_429 else "failed",
        "gnews_error": (last_err or "")[:120],
        "attempts": attempts_used,
        "needs_web_fallback": True,
    }
    return name, [], last_err, degraded


def fetch_bing_news(
    opener: urllib.request.OpenerDirector,
    q_cfg: dict[str, Any],
    timeout: float,
    hours: int = 24,
) -> tuple[str, list[dict[str, Any]], str | None]:
    name = f"bing:{q_cfg['name']}"
    params: dict[str, str] = {
        "q": q_cfg["query"],
        "format": "rss",
        "mkt": "en-US",
        "setlang": "en-US",
    }
    if hours <= 24:
        params["qft"] = 'interval="7"'
    url = "https://www.bing.com/news/search?" + urllib.parse.urlencode(params)
    try:
        data = http_get(opener, url, timeout)
        items = parse_rss_or_atom(data, "", name, is_bing=True)
        return name, items, None
    except Exception as exc:
        return name, [], str(exc)


def fetch_yahoo_ticker_rss(
    opener: urllib.request.OpenerDirector,
    ticker: str,
    timeout: float,
) -> tuple[str, list[dict[str, Any]], str | None]:
    name = f"yahoo_rss:{ticker}"
    url = (
        "https://feeds.finance.yahoo.com/rss/2.0/headline?"
        + urllib.parse.urlencode({"s": ticker, "region": "US", "lang": "en-US"})
    )
    try:
        data = http_get(opener, url, timeout)
        items = parse_rss_or_atom(data, "Yahoo Finance", name)
        return name, items, None
    except Exception as exc:
        return name, [], str(exc)


def fetch_direct_rss(
    opener: urllib.request.OpenerDirector,
    feed_cfg: dict[str, Any],
    timeout: float,
) -> tuple[str, list[dict[str, Any]], str | None]:
    name = f"rss:{feed_cfg['name']}"
    try:
        data = http_get(opener, feed_cfg["url"], timeout)
        items = parse_rss_or_atom(data, feed_cfg.get("publisher", ""), name)
        return name, items, None
    except Exception as exc:
        return name, [], str(exc)


def fetch_finnhub(
    opener: urllib.request.OpenerDirector,
    tickers: list[str],
    api_key: str,
    hours: int,
    timeout: float,
) -> tuple[str, list[dict[str, Any]], str | None]:
    name = "finnhub:company_news"
    now = datetime.now(tz=UTC)
    date_to = now.strftime("%Y-%m-%d")
    date_from = (now - timedelta(hours=max(hours, 24))).strftime("%Y-%m-%d")
    items: list[dict[str, Any]] = []
    errors: list[str] = []
    for sym in tickers:
        url = (
            "https://finnhub.io/api/v1/company-news?"
            + urllib.parse.urlencode(
                {"symbol": sym, "from": date_from, "to": date_to, "token": api_key}
            )
        )
        try:
            raw = http_get(opener, url, timeout)
            rows = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(rows, list):
                for row in rows[:25]:
                    title = clean_html(row.get("headline") or "")
                    if not title:
                        continue
                    pub = (row.get("source") or "Finnhub").strip()
                    items.append(
                        {
                            "title": strip_publisher_suffix(title, pub),
                            "url": (row.get("url") or "").strip(),
                            "publisher": pub,
                            "published_utc": parse_datetime_any(row.get("datetime")),
                            "snippet": clean_html(row.get("summary") or "")[:260],
                            "feed_channel": f"finnhub:{sym}",
                        }
                    )
        except Exception as exc:
            errors.append(f"{sym}:{exc}")
    err = "; ".join(errors) if errors and not items else None
    return name, items, err


# ---- Domestic 7x24 Fast Wire Fetchers ----


def fetch_wscn_live(
    opener: urllib.request.OpenerDirector,
    timeout: float,
) -> tuple[str, list[dict[str, Any]], str | None]:
    name = "domestic:wallstreetcn"
    url = "https://api-one-wscn.awtmt.com/apiv1/content/lives?channel=global-channel&client=pc&limit=60"
    try:
        raw = http_get(opener, url, timeout)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        rows = (data.get("data") or {}).get("items") or []
        out: list[dict[str, Any]] = []
        for row in rows:
            title = clean_html(row.get("title") or "")
            content = clean_html(row.get("content_text") or row.get("content") or "")
            text = f"{title} {content}".strip() if title else content
            if not text:
                continue
            out.append(
                {
                    "source": "华尔街见闻",
                    "text": text[:240],
                    "published_utc": parse_datetime_any(row.get("display_time")),
                    "url": row.get("uri") or "",
                }
            )
        return name, out, None
    except Exception as exc:
        return name, [], str(exc)


def fetch_sina_7x24(
    opener: urllib.request.OpenerDirector,
    timeout: float,
) -> tuple[str, list[dict[str, Any]], str | None]:
    name = "domestic:sina_7x24"
    url = "https://zhibo.sina.com.cn/api/zhibo/feed?zhibo_id=152&type=0&page=1&page_size=60"
    try:
        raw = http_get(opener, url, timeout)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        rows = (((data.get("result") or {}).get("data") or {}).get("feed") or {}).get("list") or []
        out: list[dict[str, Any]] = []
        for row in rows:
            text = clean_html(row.get("rich_text") or "")
            if not text:
                continue
            out.append(
                {
                    "source": "新浪财经7x24",
                    "text": text[:240],
                    "published_utc": parse_datetime_any(row.get("create_time"), default_tz=BJT),
                    "url": row.get("docurl") or "",
                }
            )
        return name, out, None
    except Exception as exc:
        return name, [], str(exc)


def fetch_eastmoney_7x24(
    opener: urllib.request.OpenerDirector,
    timeout: float,
) -> tuple[str, list[dict[str, Any]], str | None]:
    name = "domestic:eastmoney_7x24"
    url = (
        "https://np-weblist.eastmoney.com/comm/web/getFastNewsList?"
        "client=web&biz=web_724&fastColumn=102&sortEnd=&pageSize=60&req_trace=1"
    )
    try:
        raw = http_get(opener, url, timeout)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        rows = (data.get("data") or {}).get("fastNewsList") or []
        out: list[dict[str, Any]] = []
        for row in rows:
            title = clean_html(row.get("title") or "")
            summary = clean_html(row.get("summary") or "")
            text = f"{title} {summary}".strip() if title else summary
            if not text:
                continue
            out.append(
                {
                    "source": "东方财富7x24",
                    "text": text[:240],
                    "published_utc": parse_datetime_any(row.get("showTime"), default_tz=BJT),
                    "url": "",
                }
            )
        return name, out, None
    except Exception as exc:
        return name, [], str(exc)


def fetch_cls_telegraph(
    opener: urllib.request.OpenerDirector,
    timeout: float,
    hours: int = 6,
    max_pages: int = 3,
) -> tuple[str, list[dict[str, Any]], str | None]:
    name = "domestic:cls_telegraph"
    now_utc = datetime.now(tz=UTC)
    cutoff_ts = int((now_utc - timedelta(hours=max(1, hours))).timestamp())
    last_time = int(now_utc.timestamp())
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    first_err: str | None = None

    for _ in range(max_pages):
        params = (
            f"app=CailianpressWeb&last_time={last_time}"
            f"&os=web&refresh_type=1&rn=20&sv=8.4.6"
        )
        sign = hashlib.md5(
            hashlib.sha1(params.encode("utf-8")).hexdigest().encode("utf-8")
        ).hexdigest()
        url = f"https://www.cls.cn/v1/roll/get_roll_list?{params}&sign={sign}"
        try:
            raw = http_get(
                opener,
                url,
                timeout,
                extra_headers={"Referer": "https://www.cls.cn/telegraph"},
            )
            data = json.loads(raw.decode("utf-8", errors="replace"))
            rows = (data.get("data") or {}).get("roll_data") or []
            if not rows:
                break
            oldest_ctime: int | None = None
            for row in rows:
                rid = str(row.get("id") or "")
                if rid and rid in seen_ids:
                    continue
                if rid:
                    seen_ids.add(rid)
                ctime = row.get("ctime")
                if isinstance(ctime, (int, float)):
                    c_int = int(ctime)
                    oldest_ctime = c_int if oldest_ctime is None else min(oldest_ctime, c_int)
                title = clean_html(row.get("title") or "")
                content = clean_html(row.get("content") or row.get("brief") or "")
                if title and content and not content.startswith(title[:12]):
                    text = f"{title} {content}".strip()
                else:
                    text = content or title
                if not text:
                    continue
                out.append(
                    {
                        "source": "财联社电报",
                        "text": text[:240],
                        "published_utc": parse_datetime_any(ctime),
                        "url": row.get("shareurl") or "",
                    }
                )
            if oldest_ctime is None or oldest_ctime >= last_time or oldest_ctime < cutoff_ts:
                break
            last_time = oldest_ctime
        except Exception as exc:
            first_err = str(exc)
            break

    if not out and first_err:
        return name, [], first_err
    return name, out, None


# ---- US Market Pulse (Pre-Market Context) ----


def fetch_yahoo_quote(
    opener: urllib.request.OpenerDirector,
    item_cfg: dict[str, str],
    timeout: float,
) -> dict[str, Any] | None:
    sym = item_cfg["symbol"]
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?interval=1d&range=5d"
    try:
        raw = http_get(opener, url, timeout)
        data = json.loads(raw.decode("utf-8", errors="replace"))
        res = (data.get("chart") or {}).get("result") or []
        if not res:
            return None
        meta = res[0].get("meta") or {}
        closes = [
            c
            for c in ((((res[0].get("indicators") or {}).get("quote") or [{}])[0]).get("close") or [])
            if c is not None
        ]
        price = meta.get("regularMarketPrice")
        prev = meta.get("chartPreviousClose")
        if len(closes) >= 2:
            if price is None:
                price = closes[-1]
            prev = closes[-2]
        if price is None or not prev:
            return None
        pct = (float(price) - float(prev)) / float(prev) * 100.0
        return {
            "symbol": sym,
            "label": item_cfg.get("label", sym),
            "price": round(float(price), 2),
            "change_pct": f"{pct:+.2f}%",
        }
    except Exception:
        return None


# ---- Scoring, Segment Tagging, Clustering & Seen-State Logic ----


def classify_publisher_tier(publisher: str, cfg: dict[str, Any]) -> str:
    p = publisher.lower()
    for name in cfg.get("tier1_publishers", []):
        if name in p:
            return "T1"
    for name in cfg.get("tier2_publishers", []):
        if name in p:
            return "T2"
    return "T3"


def is_blacklisted(publisher: str, title: str, cfg: dict[str, Any]) -> bool:
    p = publisher.lower()
    t = title.lower()
    for bad in cfg.get("noise_publisher_blacklist", []):
        if bad in p:
            return True
    clickbait_patterns = (
        r"\b\d+\s+(ai\s+)?stocks\s+to\s+buy\b",
        r"\bshould\s+you\s+buy\b",
        r"\bis\s+\w+\s+stock\s+a\s+buy\b",
        r"\bbetter\s+buy\s*:",
        r"\bstock\s+price\s+prediction\b",
        r"\bdividend\s+stock",
    )
    return any(re.search(pat, t) for pat in clickbait_patterns)


def extract_matched_terms(text: str, terms: list[str] | set[str]) -> list[str]:
    lowered = text.lower()
    found: list[str] = []
    for term in terms:
        t = term.lower()
        if len(t) <= 3 and t.isascii():
            if re.search(rf"\b{re.escape(t)}\b", lowered):
                found.append(term)
        else:
            if t in lowered:
                found.append(term)
    return found


def tag_ai_segments(text: str, segment_kw: dict[str, list[str]]) -> list[str]:
    scored: list[tuple[int, str]] = []
    for seg_name, kws in segment_kw.items():
        hits = extract_matched_terms(text, kws)
        if hits:
            scored.append((len(hits), seg_name))
    scored.sort(reverse=True)
    return [name for _, name in scored] or ["AI综合"]


def load_seen_cache_with_meta(path: Path) -> tuple[list[dict[str, Any]], datetime | None]:
    if not path.exists():
        return [], None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            updated_utc = parse_datetime_any(data.get("updated_at_utc"))
            return data.get("entries", []), updated_utc
        return [], None
    except Exception:
        return [], None


def load_seen_cache(path: Path) -> list[dict[str, Any]]:
    entries, _ = load_seen_cache_with_meta(path)
    return entries


def score_and_dedupe(
    raw_items: list[dict[str, Any]],
    cfg: dict[str, Any],
    seen_entries: list[dict[str, Any]],
    now_utc: datetime,
    hours: int,
    ignore_seen: bool,
    prev_commit_utc: datetime | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    stats = {
        "raw_total": len(raw_items),
        "out_of_window": 0,
        "noise_blacklisted": 0,
        "irrelevant_filtered": 0,
        "cross_source_merged": 0,
        "already_seen_skipped": 0,
        "escalation_flagged": 0,
    }

    cutoff = now_utc - timedelta(hours=hours)
    future_limit = now_utc + timedelta(minutes=15)

    core_entities = cfg.get("core_entities", [])
    high_signal_kw = cfg.get("high_signal_keywords", [])
    escalation_kw = cfg.get("escalation_keywords", [])
    segment_kw = cfg.get("segment_keywords", {})

    filtered: list[dict[str, Any]] = []
    for it in raw_items:
        dt = it.get("published_utc")
        if dt is None or dt < cutoff or dt > future_limit:
            stats["out_of_window"] += 1
            continue

        pub = it.get("publisher", "")
        title = it.get("title", "")
        snippet = it.get("snippet", "")
        combined = f"{title} {snippet}"

        if is_blacklisted(pub, title, cfg):
            stats["noise_blacklisted"] += 1
            continue

        entities = extract_matched_terms(combined, core_entities)
        signals = extract_matched_terms(combined, high_signal_kw)
        broad_hits = extract_matched_terms(combined, BROAD_AI_RELEVANCE)

        if not entities and len(broad_hits) < 2:
            stats["irrelevant_filtered"] += 1
            continue
        if entities and not signals and not broad_hits:
            stats["irrelevant_filtered"] += 1
            continue

        tier = classify_publisher_tier(pub, cfg)
        china_hits = extract_matched_terms(combined, CHINA_DOMESTIC_MARKERS)
        esc_hits = extract_matched_terms(combined, escalation_kw)
        segments = tag_ai_segments(combined, segment_kw)

        age_min = max(0, int((now_utc - dt).total_seconds() // 60))
        score = {"T1": 35, "T2": 20, "T3": 6}[tier]
        score += min(32, len(signals) * 8)
        score += min(24, len(entities) * 6)
        if china_hits and (signals or broad_hits):
            score += 14
        if age_min <= 60:
            score += 15
        elif age_min <= 180:
            score += 8
        if "exclusive" in [s.lower() for s in signals]:
            score += 18

        tokens = normalize_tokens(title)
        filtered.append(
            {
                "id": make_item_id(title, pub),
                "title": title,
                "publisher": pub,
                "tier": tier,
                "ai_segments": segments,
                "url": it.get("url", ""),
                "published_utc": dt,
                "latest_published_utc": dt,
                "published_bjt": dt.astimezone(BJT).strftime("%Y-%m-%d %H:%M"),
                "age_minutes": age_min,
                "snippet": snippet,
                "feed_channel": it.get("feed_channel", ""),
                "matched_entities": entities[:8],
                "matched_signals": signals[:8],
                "escalation_hits": list(esc_hits),
                "latest_escalation_title": "",
                "score": score,
                "tokens": tokens,
                "also_reported_by": [],
                "cluster_t12_publishers": [pub] if (pub and tier in ("T1", "T2")) else [],
            }
        )

    tier_rank = {"T1": 0, "T2": 1, "T3": 2}
    filtered.sort(
        key=lambda x: (tier_rank[x["tier"]], -x["score"], x["published_utc"])
    )

    clusters: list[dict[str, Any]] = []
    for item in filtered:
        merged = False
        item_ents = set(x.lower() for x in item["matched_entities"])
        item_full_tokens = normalize_tokens(f"{item['title']} {item['snippet']}")
        for existing in clusters:
            sim = jaccard(item["tokens"], existing["tokens"])
            existing_ents = set(x.lower() for x in existing["matched_entities"])
            shared_ents = item_ents & existing_ents
            is_t3_rewrite = (
                item["tier"] == "T3"
                and existing["tier"] in ("T1", "T2")
                and not item["escalation_hits"]
                and (
                    len(shared_ents) >= 3
                    or (
                        len(shared_ents) >= 2
                        and jaccard(item_full_tokens, existing["tokens"]) >= 0.28
                    )
                )
            )
            if (
                sim >= 0.50
                or is_t3_rewrite
                or (item["url"] and existing["url"] and item["url"] == existing["url"])
            ):
                stats["cross_source_merged"] += 1
                if item["publisher"] != existing["publisher"] and item["publisher"] not in existing["also_reported_by"]:
                    existing["also_reported_by"].append(item["publisher"])
                    if item["tier"] in ("T1", "T2"):
                        existing["score"] += 12
                        if item["publisher"] not in existing["cluster_t12_publishers"]:
                            existing["cluster_t12_publishers"].append(item["publisher"])
                    elif len(existing["also_reported_by"]) <= 3:
                        existing["score"] += 4
                if item["escalation_hits"]:
                    existing_esc_lower = {e.lower() for e in existing["escalation_hits"]}
                    for eh in item["escalation_hits"]:
                        if eh.lower() not in existing_esc_lower:
                            existing["escalation_hits"].append(eh)
                            existing_esc_lower.add(eh.lower())
                    if not existing["latest_escalation_title"]:
                        existing["latest_escalation_title"] = f"{item['publisher']}: {item['title']}"
                if item["published_utc"] < existing["published_utc"]:
                    existing["published_utc"] = item["published_utc"]
                    existing["published_bjt"] = item["published_bjt"]
                    existing["age_minutes"] = item["age_minutes"]
                if item["published_utc"] > existing["latest_published_utc"]:
                    existing["latest_published_utc"] = item["published_utc"]
                if not existing["snippet"] and item["snippet"]:
                    existing["snippet"] = item["snippet"]
                merged = True
                break
        if not merged:
            clusters.append(item)

    seen_prepared = []
    seen_by_id: dict[str, dict[str, Any]] = {}
    for e in seen_entries:
        raw_pubs = e.get("publishers")
        if isinstance(raw_pubs, list) and raw_pubs:
            pub_set = {str(p).strip().lower() for p in raw_pubs if str(p).strip()}
        else:
            p0 = str(e.get("publisher") or "").strip().lower()
            pub_set = {p0} if p0 else set()
        prep = {
            "id": e.get("id", ""),
            "title": e.get("title", ""),
            "publisher": e.get("publisher", ""),
            "publishers": pub_set,
            "had_escalation": bool(e.get("had_escalation", False)),
            "tokens": set(e.get("tokens", [])),
            "entities": set(x.lower() for x in e.get("entities", [])),
        }
        seen_prepared.append(prep)
        if prep["id"]:
            seen_by_id[prep["id"]] = prep

    final_items: list[dict[str, Any]] = []
    for item in clusters:
        status = "NEW"
        related_seen = ""
        new_corroborating_sources: list[str] = []

        if not ignore_seen:
            item_ent_set = set(x.lower() for x in item["matched_entities"])
            matched_seen: dict[str, Any] | None = seen_by_id.get(item["id"])
            is_exact_seen = False
            is_escalation = False

            if matched_seen is None:
                for se in seen_prepared:
                    sim = jaccard(item["tokens"], se["tokens"])
                    same_pub = item["publisher"].lower() == se["publisher"].lower()
                    if (sim >= 0.68 and same_pub) or sim >= 0.78:
                        matched_seen = se
                        break

            if matched_seen is not None:
                # Even if the primary cluster item was already seen in an earlier run,
                # check whether a new T1/T2 corroborating source or a new denial/response
                # joined this cluster since the previous run.
                new_t12 = [
                    p
                    for p in item["cluster_t12_publishers"]
                    if p.lower() not in matched_seen["publishers"]
                ]
                new_esc = bool(item["escalation_hits"]) and not matched_seen["had_escalation"]
                if new_t12 or new_esc:
                    is_escalation = True
                    related_seen = matched_seen["title"]
                    new_corroborating_sources = new_t12
                else:
                    is_exact_seen = True
            else:
                for se in seen_prepared:
                    sim = jaccard(item["tokens"], se["tokens"])
                    same_pub = item["publisher"].lower() == se["publisher"].lower()
                    shared_ent = item_ent_set & se["entities"]
                    if shared_ent and (sim >= 0.28 or len(shared_ent) >= 2):
                        if item["escalation_hits"]:
                            is_escalation = True
                            related_seen = se["title"]
                            break
                        if not same_pub and item["tier"] in ("T1", "T2") and sim >= 0.35:
                            is_escalation = True
                            related_seen = se["title"]
                            new_corroborating_sources = [item["publisher"]]
                            break

            if is_exact_seen:
                stats["already_seen_skipped"] += 1
                continue
            if is_escalation:
                status = "ESCALATION_OR_RESPONSE"
                item["score"] += 25
                stats["escalation_flagged"] += 1

        all_pubs = [item["publisher"]] + [
            p for p in item["also_reported_by"] if p != item["publisher"]
        ]
        clean_out: dict[str, Any] = {
            "id": item["id"],
            "status": status,
            "score": item["score"],
            "tier": item["tier"],
            "ai_segments": item["ai_segments"],
            "publisher": item["publisher"],
            "also_reported_by": item["also_reported_by"],
            "published_bjt": item["published_bjt"],
            "age_minutes": item["age_minutes"],
            "snippet": item["snippet"],
            "title": item["title"],
            "url": item["url"],
            "matched_entities": item["matched_entities"],
            "matched_signals": item["matched_signals"],
            "escalation_hits": item["escalation_hits"],
            "tokens": sorted(item["tokens"]),
            "all_publishers": all_pubs,
        }
        if prev_commit_utc is not None:
            clean_out["published_since_prev_commit"] = bool(
                item["latest_published_utc"] > prev_commit_utc
            )
        if related_seen:
            clean_out["related_seen_title"] = related_seen
        if new_corroborating_sources:
            clean_out["new_corroborating_sources"] = new_corroborating_sources
        if item["latest_escalation_title"]:
            clean_out["latest_escalation_title"] = item["latest_escalation_title"]
        final_items.append(clean_out)

    final_items.sort(
        key=lambda x: (
            0 if x["status"] == "ESCALATION_OR_RESPONSE" else 1,
            -x["score"],
            x["age_minutes"],
        )
    )
    return final_items, stats


def select_balanced_top(
    ranked_items: list[dict[str, Any]],
    max_items: int,
) -> list[dict[str, Any]]:
    """
    Preserve global top priority while guaranteeing minimum representation for
    each AI value-chain segment (上游算力芯片 / 中游大模型 / 下游AI应用与端侧)
    so heavy chip-news days never crowd out model or AI-app catalysts.
    """
    if len(ranked_items) <= max_items:
        return ranked_items

    min_per_seg = max(3, min(6, max_items // 5))
    target_segments = ("上游算力芯片", "中游大模型", "下游AI应用与端侧")
    selected_ids: set[str] = set()
    selected: list[dict[str, Any]] = []

    # Step 1: Reserve top candidates per AI segment
    for seg in target_segments:
        count = 0
        for it in ranked_items:
            if it["id"] in selected_ids:
                continue
            if it["ai_segments"][0] == seg:
                selected.append(it)
                selected_ids.add(it["id"])
                count += 1
                if count >= min_per_seg:
                    break

    # Step 2: Fill remaining budget by global rank
    for it in ranked_items:
        if len(selected) >= max_items:
            break
        if it["id"] not in selected_ids:
            selected.append(it)
            selected_ids.add(it["id"])

    selected.sort(
        key=lambda x: (
            0 if x["status"] == "ESCALATION_OR_RESPONSE" else 1,
            -x["score"],
            x["age_minutes"],
        )
    )
    return selected[:max_items]


def filter_domestic_wires(
    rows: list[dict[str, Any]],
    keywords: list[str],
    now_utc: datetime,
    hours: int,
    max_items: int,
) -> tuple[list[dict[str, Any]], int]:
    cutoff = now_utc - timedelta(hours=hours)
    lowered_kw = [k.lower() for k in keywords]
    seen_prefix: set[str] = set()
    relevant: list[dict[str, Any]] = []
    in_window_total = 0

    for row in rows:
        dt = row.get("published_utc")
        if dt is None or dt < cutoff:
            continue
        in_window_total += 1
        text = row.get("text", "")
        text_l = text.lower()
        if not any(kw in text_l for kw in lowered_kw):
            continue
        key = re.sub(r"\s+", "", text)[:32]
        if key in seen_prefix:
            continue
        seen_prefix.add(key)
        age_min = max(0, int((now_utc - dt).total_seconds() // 60))
        relevant.append(
            {
                "source": row["source"],
                "published_bjt": dt.astimezone(BJT).strftime("%Y-%m-%d %H:%M"),
                "age_minutes": age_min,
                "text": text,
            }
        )

    relevant.sort(key=lambda x: x["age_minutes"])
    return relevant[:max_items], in_window_total


def main() -> int:
    parser = argparse.ArgumentParser(description="ai-wire: fetch full AI upstream/downstream intel & domestic wires.")
    parser.add_argument(
        "--mode",
        choices=("premarket", "midday", "postmarket"),
        default="midday",
        help="Trading session preset mode.",
    )
    parser.add_argument("--hours", type=int, default=None, help="Override lookback hours.")
    parser.add_argument("--limit", type=int, default=None, help="Override max overseas items.")
    parser.add_argument("--proxy", type=str, default=None, help="Explicit HTTP/SOCKS proxy URL.")
    parser.add_argument(
        "--ignore-seen",
        action="store_true",
        help="Do not skip previously seen items.",
    )
    parser.add_argument(
        "--with-market",
        action="store_true",
        help="Force include US AI/semiconductor/China-tech market pulse.",
    )
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="Optional custom watchlist.json path (defaults to ./config/watchlist.json or skill resources/watchlist.json).",
    )
    parser.add_argument(
        "--state-dir",
        type=str,
        default=None,
        help="Optional state directory (defaults to <skill_dir>/state).",
    )
    parser.add_argument(
        "--report-dir",
        type=str,
        default=None,
        help="Optional daily reports directory (defaults to <cwd>/reports).",
    )
    args = parser.parse_args()

    skill_dir = get_skill_dir()
    cfg_path = resolve_config_path(skill_dir, args.config)
    state_dir = resolve_state_dir(skill_dir, args.state_dir)
    report_dir = Path(args.report_dir).expanduser().resolve() if args.report_dir else (Path.cwd() / "reports")
    seen_path = state_dir / "seen_cache.json"
    last_fetch_path = state_dir / "last_fetch.json"

    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    enrich_config_with_unlisted_watchlist(cfg)
    mode_cfg = cfg["mode_defaults"][args.mode]

    hours = args.hours if args.hours is not None else int(mode_cfg["hours"])
    max_overseas = args.limit if args.limit is not None else int(mode_cfg["max_overseas_items"])
    max_domestic = int(mode_cfg["max_domestic_items"])
    timeout = float(mode_cfg["timeout_sec"])
    gnews_when = mode_cfg["gnews_when"] if args.hours is None else f"{max(1, hours)}h"
    include_market = bool(args.with_market or mode_cfg.get("include_us_market_pulse"))

    proxy_url = args.proxy or cfg.get("proxy") or None
    opener = build_opener(proxy_url)

    run_t0 = time.perf_counter()
    now_utc = datetime.now(tz=UTC)
    now_bjt = now_utc.astimezone(BJT)

    gnews_max_conc = max(1, int(mode_cfg.get("gnews_max_concurrency", 2)))
    gnews_retries = max(0, int(mode_cfg.get("gnews_retries", 3)))
    gnews_backoff = float(mode_cfg.get("gnews_backoff_base_sec", 2.0))
    raw_stagger = mode_cfg.get("gnews_stagger_range")
    if isinstance(raw_stagger, list) and len(raw_stagger) == 2:
        gnews_stagger = (float(raw_stagger[0]), float(raw_stagger[1]))
    else:
        gnews_stagger = (0.3, 0.6) if args.mode == "midday" else (0.5, 1.0)

    finnhub_key = os.environ.get(cfg.get("finnhub_api_key_env", "FINNHUB_API_KEY"), "").strip()

    overseas_raw: list[dict[str, Any]] = []
    domestic_raw: list[dict[str, Any]] = []
    market_pulse: list[dict[str, Any]] = []
    source_health: dict[str, str] = {}
    degraded_sources: list[dict[str, Any]] = []

    gnews_sem = threading.Semaphore(gnews_max_conc)
    pace_lock = threading.Lock()
    pace_state: dict[str, Any] = {"next_allowed": 0.0, "exhausted_429": 0}

    with concurrent.futures.ThreadPoolExecutor(max_workers=28) as pool:
        gnews_futs: list[concurrent.futures.Future] = []
        overseas_futs: list[concurrent.futures.Future] = []
        for q in cfg.get("google_news_queries", []):
            gnews_futs.append(
                pool.submit(
                    fetch_google_news,
                    opener,
                    q,
                    gnews_when,
                    timeout,
                    gnews_sem,
                    pace_lock,
                    pace_state,
                    gnews_stagger,
                    gnews_retries,
                    gnews_backoff,
                    hours,
                )
            )
        for q in cfg.get("bing_news_queries", []):
            overseas_futs.append(pool.submit(fetch_bing_news, opener, q, timeout, hours))
        for sym in cfg.get("yahoo_finance_tickers", []):
            overseas_futs.append(pool.submit(fetch_yahoo_ticker_rss, opener, sym, timeout))
        for feed in cfg.get("direct_rss_feeds", []):
            overseas_futs.append(pool.submit(fetch_direct_rss, opener, feed, timeout))
        if finnhub_key:
            overseas_futs.append(
                pool.submit(
                    fetch_finnhub,
                    opener,
                    cfg.get("finnhub_tickers", []),
                    finnhub_key,
                    hours,
                    timeout,
                )
            )

        domestic_futs = [
            pool.submit(fetch_cls_telegraph, opener, timeout, hours),
            pool.submit(fetch_wscn_live, opener, timeout),
            pool.submit(fetch_sina_7x24, opener, timeout),
            pool.submit(fetch_eastmoney_7x24, opener, timeout),
        ]

        market_futs = []
        if include_market:
            for m_cfg in cfg.get("us_market_pulse_tickers", []):
                market_futs.append(pool.submit(fetch_yahoo_quote, opener, m_cfg, timeout))

        for fut in concurrent.futures.as_completed(gnews_futs):
            name, items, err, degraded = fut.result()
            if degraded:
                degraded_sources.append(degraded)
            if err:
                source_health[name] = f"ERR: {err[:120]}"
            elif degraded and degraded.get("status") == "fallback_bing":
                source_health[name] = (
                    f"FALLBACK:bing ({len(items)}) [gnews: {degraded.get('gnews_error', '')[:60]}]"
                )
                overseas_raw.extend(items)
            elif degraded and degraded.get("status") == "recovered_on_retry":
                source_health[name] = f"OK ({len(items)}) [retried x{degraded.get('attempts', 2) - 1}]"
                overseas_raw.extend(items)
            else:
                source_health[name] = f"OK ({len(items)})"
                overseas_raw.extend(items)

        for fut in concurrent.futures.as_completed(overseas_futs):
            name, items, err = fut.result()
            if err:
                source_health[name] = f"ERR: {err[:120]}"
            else:
                source_health[name] = f"OK ({len(items)})"
                overseas_raw.extend(items)

        for fut in concurrent.futures.as_completed(domestic_futs):
            name, items, err = fut.result()
            if err:
                source_health[name] = f"ERR: {err[:120]}"
            else:
                source_health[name] = f"OK ({len(items)})"
                domestic_raw.extend(items)

        for fut in concurrent.futures.as_completed(market_futs):
            res = fut.result()
            if res:
                market_pulse.append(res)

    seen_entries, prev_commit_utc = load_seen_cache_with_meta(seen_path)
    ranked_overseas, filter_stats = score_and_dedupe(
        overseas_raw, cfg, seen_entries, now_utc, hours, args.ignore_seen, prev_commit_utc
    )
    top_overseas = select_balanced_top(ranked_overseas, max_overseas)

    # Segment breakdown summary across returned overseas candidates
    segment_counts: dict[str, int] = {}
    for it in top_overseas:
        primary_seg = it["ai_segments"][0]
        segment_counts[primary_seg] = segment_counts.get(primary_seg, 0) + 1

    domestic_snapshot, domestic_in_window = filter_domestic_wires(
        domestic_raw,
        cfg.get("domestic_filter_keywords", []),
        now_utc,
        hours,
        max_domestic,
    )

    ipo_alerts: list[dict[str, Any]] = []
    ipo_check_meta: dict[str, Any] = {"action": "unavailable"}
    if check_ipo is not None:
        try:
            news_texts = [
                f"{it['title']} {it.get('snippet', '')}" for it in top_overseas
            ] + [d.get("text", "") for d in domestic_snapshot]
            ipo_alerts, ipo_check_meta = check_ipo.run_watchlist_ipo_check(
                opener=opener,
                cfg=cfg,
                state_dir=state_dir,
                mode=args.mode,
                now_utc=now_utc,
                news_texts=news_texts,
                force=False,
                timeout=min(timeout, 7.0),
            )
        except Exception as exc:
            ipo_check_meta = {"action": "error", "error": str(exc)[:120]}

    # Persist ALL deduplicated candidates (not just Top-N) so lower-ranked old items
    # scanned in an earlier run don't bubble up as fake "NEW" items on a rapid re-run.
    state_payload = {
        "fetched_at_bjt": now_bjt.strftime("%Y-%m-%d %H:%M:%S"),
        "fetched_at_utc": now_utc.isoformat(),
        "mode": args.mode,
        "hours": hours,
        "items": [
            {
                "id": it["id"],
                "title": it["title"],
                "publisher": it["publisher"],
                "publishers": it.get("all_publishers") or [it["publisher"]],
                "had_escalation": bool(it.get("escalation_hits")),
                "tokens": it["tokens"],
                "entities": it["matched_entities"],
                "seen_at_utc": now_utc.isoformat(),
            }
            for it in ranked_overseas
        ],
    }
    last_fetch_path.write_text(
        json.dumps(state_payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    stdout_items = []
    for it in top_overseas:
        item_copy = dict(it)
        item_copy.pop("tokens", None)
        item_copy.pop("all_publishers", None)
        stdout_items.append(item_copy)

    output = {
        "meta": {
            "skill": "ai-wire",
            "mode": args.mode,
            "run_time_bjt": now_bjt.strftime("%Y-%m-%d %H:%M:%S"),
            "prev_commit_bjt": prev_commit_utc.astimezone(BJT).strftime("%Y-%m-%d %H:%M:%S") if prev_commit_utc else "",
            "lookback_hours": hours,
            "config_file": cfg_path.as_posix(),
            "report_file": (report_dir / f"{now_bjt.strftime('%Y-%m-%d')}.md").as_posix(),
            "finnhub_enabled": bool(finnhub_key),
            "overseas_returned": len(stdout_items),
            "overseas_total_candidates": len(ranked_overseas),
            "saved_to_seen_candidates": len(ranked_overseas),
            "segment_breakdown": segment_counts,
            "domestic_relevant_returned": len(domestic_snapshot),
            "domestic_in_window_scanned": domestic_in_window,
            "elapsed_sec": round(time.perf_counter() - run_t0, 2),
            "degraded_sources": degraded_sources,
            "filter_stats": filter_stats,
            "ipo_check": ipo_check_meta,
        },
        "source_health": source_health,
        "us_market_pulse": market_pulse,
        "ipo_alerts": ipo_alerts,
        "overseas_items": stdout_items,
        "domestic_wire_snapshot": domestic_snapshot,
    }
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
