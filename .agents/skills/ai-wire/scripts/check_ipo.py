#!/usr/bin/env python3
"""
ai-wire helper: Check whether watched unlisted AI companies (or ad-hoc company
names) have publicly listed on CN (A-share), HK, or US stock exchanges using
free public search endpoints (Tencent Smartbox for CN/HK + fallback US, Yahoo
Finance for US).

Standard-library-only (Python 3.11+). Designed to be both:
  1. Imported by fetch_intel.py for zero-extra-approval TTL-cached IPO checks.
  2. Invoked directly as a CLI for on-demand lookup or false-positive dismissal:
       python scripts/check_ipo.py --lookup "燧原科技"
       python scripts/check_ipo.py --check-watchlist --force
       python scripts/check_ipo.py --dismiss "智元机器人" "300000.SZ"
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import ssl
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

UTC = timezone.utc
BJT = timezone(timedelta(hours=8))

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

# Allowed US primary equity exchanges on Yahoo Finance (exclude OTC/PNK & foreign)
US_PRIMARY_EXCHANGES = {
    "NMS", "NGM", "NCM", "NAS", "NASDAQ",
    "NYQ", "NYS", "NYSE",
    "ASE", "PCX", "BTS", "BATS", "ARCX", "IEX",
}

NON_EQUITY_NAME_MARKERS = (
    "转债", "可转债", "ETF", "LOF", "基金", "指数", "债券",
    "购", "沽", "牛", "熊", "界内", "涡轮", "权证", "认购", "认沽",
    "REIT", "国债", "企债", "退市",
)

US_NON_OPERATING_MARKERS = (
    "income trust", "income fund", "closed-end", "cef", "etf", "etn",
    "mutual fund", "warrant", "rights", "units", "acquisition corp",
)


def get_skill_dir() -> Path:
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


def http_get_text(
    opener: urllib.request.OpenerDirector,
    url: str,
    timeout: float = 6.0,
    extra_headers: dict[str, str] | None = None,
) -> str:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    }
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    with opener.open(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace").strip()


def _is_clean_cn_hk_name(name: str) -> bool:
    if not name:
        return False
    upper = name.upper()
    for bad in NON_EQUITY_NAME_MARKERS:
        if bad in name or bad in upper:
            return False
    if name.endswith("退"):
        return False
    return True


def _decode_u_escapes(text: str) -> str:
    return re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), text)


def _normalize_tencent_equity(
    raw_entry: str,
    allowed_markets: set[str],
) -> dict[str, Any] | None:
    """
    Parse one Tencent Smartbox record: `mkt~code~name~pinyin~type_tag`
    Examples:
      sh~688801~燧原科技U~sykju~GP-A-KCB
      hk~02513~智谱~zp~GP
      us~NVDA.OQ~英伟达~ywd~GP
    """
    parts = raw_entry.split("~")
    if len(parts) < 5:
        return None
    mkt = parts[0].strip().lower()
    code_raw = parts[1].strip()
    name = _decode_u_escapes(parts[2].strip())
    type_tag = parts[4].strip().upper()

    # Keep only common equities (GP, GP-A, GP-A-KCB, GP-A-CYB, GP-A-BJ, etc.)
    if not (type_tag == "GP" or type_tag.startswith("GP-A")):
        return None
    if not code_raw or not name:
        return None

    market = ""
    symbol = ""
    board = type_tag

    if mkt in ("sh", "sz", "bj"):
        if not _is_clean_cn_hk_name(name) or not re.fullmatch(r"\d{6}", code_raw):
            return None
        market = "CN"
        symbol = f"{code_raw}.{mkt.upper()}"
        board_map = {
            "GP-A-KCB": "科创板",
            "GP-A-CYB": "创业板",
            "GP-A-BJ": "北交所",
            "GP-A": "A股主板",
        }
        board = board_map.get(type_tag, type_tag)
    elif mkt == "hk":
        if not _is_clean_cn_hk_name(name) or not re.fullmatch(r"\d{4,5}", code_raw):
            return None
        padded = code_raw.zfill(5)
        if int(padded) >= 10000:
            return None
        market = "HK"
        symbol = f"{padded}.HK"
        board = "港股"
    elif mkt == "us":
        # Tencent US codes look like NVDA.OQ / BABA.N
        base_code = code_raw.split(".")[0].upper()
        if not re.fullmatch(r"[A-Z][A-Z0-9\-]{0,5}", base_code):
            return None
        if any(bad in name.lower() for bad in US_NON_OPERATING_MARKERS):
            return None
        market = "US"
        symbol = base_code
        board = "美股"
    else:
        return None

    if allowed_markets and market not in allowed_markets:
        return None

    return {
        "symbol": symbol,
        "code": symbol.split(".")[0],
        "name": name,
        "market": market,
        "board": board,
        "source": "tencent",
    }


def search_tencent_smartbox(
    opener: urllib.request.OpenerDirector,
    query: str,
    allowed_markets: set[str],
    timeout: float = 6.0,
) -> tuple[list[dict[str, Any]], str | None]:
    url = (
        "https://smartbox.gtimg.cn/s3/?"
        + urllib.parse.urlencode({"v": "2", "t": "all", "q": query})
    )
    try:
        raw = http_get_text(opener, url, timeout=timeout, extra_headers={"User-Agent": "Mozilla/5.0"})
        m = re.search(r'v_hint="([^"]*)"', raw)
        if not m:
            return [], None
        payload = m.group(1).strip()
        if not payload or payload == "N":
            return [], None
        results: list[dict[str, Any]] = []
        seen_sym: set[str] = set()
        for entry in payload.split("^"):
            item = _normalize_tencent_equity(entry, allowed_markets)
            if item and item["symbol"] not in seen_sym:
                seen_sym.add(item["symbol"])
                results.append(item)
        return results, None
    except Exception as exc:
        return [], str(exc)


def search_yahoo_equities(
    opener: urllib.request.OpenerDirector,
    query: str,
    allowed_markets: set[str],
    timeout: float = 6.0,
) -> tuple[list[dict[str, Any]], str | None]:
    url = (
        "https://query1.finance.yahoo.com/v1/finance/search?"
        + urllib.parse.urlencode(
            {
                "q": query,
                "quotesCount": "8",
                "newsCount": "0",
                "enableFuzzyQuery": "false",
            }
        )
    )
    try:
        raw = http_get_text(opener, url, timeout=timeout)
        data = json.loads(raw)
        quotes = data.get("quotes") or []
        results: list[dict[str, Any]] = []
        seen_sym: set[str] = set()
        for q in quotes:
            if str(q.get("quoteType") or "").upper() != "EQUITY":
                continue
            sym = str(q.get("symbol") or "").strip().upper()
            exch = str(q.get("exchange") or "").strip().upper()
            exch_disp = str(q.get("exchDisp") or exch).strip()
            name = str(q.get("longname") or q.get("shortname") or "").strip()
            if not sym or not name:
                continue
            name_l = name.lower()
            if any(bad in name_l for bad in US_NON_OPERATING_MARKERS):
                continue

            market = ""
            norm_sym = sym
            if sym.endswith(".HK"):
                digits = sym[:-3]
                if not digits.isdigit() or int(digits) >= 10000:
                    continue
                norm_sym = f"{digits.zfill(5)}.HK"
                market = "HK"
            elif sym.endswith(".SS"):
                norm_sym = f"{sym[:-3]}.SH"
                market = "CN"
            elif sym.endswith(".SZ"):
                norm_sym = sym
                market = "CN"
            elif exch in US_PRIMARY_EXCHANGES and "." not in sym:
                market = "US"
            else:
                continue

            if allowed_markets and market not in allowed_markets:
                continue
            if norm_sym in seen_sym:
                continue
            seen_sym.add(norm_sym)
            results.append(
                {
                    "symbol": norm_sym,
                    "code": norm_sym.split(".")[0],
                    "name": name,
                    "market": market,
                    "board": exch_disp,
                    "source": "yahoo",
                }
            )
        return results, None
    except Exception as exc:
        return [], str(exc)


def _matches_entity_strict(candidate_name: str, match_terms: list[str]) -> bool:
    """
    Require a strong name match for automated watchlist scans to prevent noisy
    fuzzy false positives (e.g. generic substrings or unrelated companies).
    """
    if not match_terms:
        return True
    norm_name = re.sub(
        r"[\s\-_.,()（）股份有限科技集团公司IncCorpLtdPBC]+",
        "",
        candidate_name,
        flags=re.IGNORECASE,
    ).lower()
    raw_lower = candidate_name.lower()

    for term in match_terms:
        t = term.strip()
        if not t:
            continue
        t_lower = t.lower()
        if t_lower.isascii():
            if len(t_lower) <= 3:
                if re.search(rf"\b{re.escape(t_lower)}\b", raw_lower):
                    return True
            else:
                norm_t = re.sub(r"[\s\-_.,]+", "", t_lower)
                if norm_t and (norm_t in norm_name or t_lower in raw_lower):
                    return True
        else:
            if t_lower in raw_lower or t_lower in norm_name:
                return True
    return False


def lookup_company(
    opener: urllib.request.OpenerDirector,
    queries: list[str],
    markets: list[str] | None = None,
    match_terms: list[str] | None = None,
    strict: bool = False,
    timeout: float = 6.0,
) -> tuple[list[dict[str, Any]], list[str]]:
    allowed = {m.upper() for m in (markets or ["CN", "HK", "US"])}
    collected: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    need_cn_hk = bool(allowed & {"CN", "HK"}) or (not allowed)
    need_yahoo = ("US" in allowed) or bool(allowed & {"HK"})

    for q in queries:
        q = q.strip()
        if not q:
            continue
        if need_cn_hk:
            rows, err = search_tencent_smartbox(opener, q, allowed & {"CN", "HK"}, timeout=timeout)
            if err:
                errors.append(f"tencent({q}): {err[:80]}")
            for r in rows:
                if strict and not _matches_entity_strict(r["name"], match_terms or []):
                    continue
                collected.setdefault(r["symbol"], r)
        if need_yahoo and q.isascii():
            rows, err = search_yahoo_equities(opener, q, allowed, timeout=timeout)
            if err:
                errors.append(f"yahoo({q}): {err[:80]}")
                if "US" in allowed:
                    fb_rows, fb_err = search_tencent_smartbox(opener, q, {"US"}, timeout=timeout)
                    if not fb_err:
                        rows = fb_rows
            for r in rows:
                if strict and not _matches_entity_strict(r["name"], match_terms or []):
                    continue
                collected.setdefault(r["symbol"], r)

    return list(collected.values()), errors


# ---- Cache & Dismissal Persistence ----


def load_ipo_cache(cache_path: Path) -> dict[str, Any]:
    if not cache_path.exists():
        return {"version": 1, "last_full_scan_utc": "", "entities": {}, "dismissed_matches": {}}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("version", 1)
            data.setdefault("last_full_scan_utc", "")
            data.setdefault("entities", {})
            data.setdefault("dismissed_matches", {})
            return data
    except Exception:
        pass
    return {"version": 1, "last_full_scan_utc": "", "entities": {}, "dismissed_matches": {}}


def save_ipo_cache(cache_path: Path, cache: dict[str, Any]) -> None:
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def dismiss_false_positive(cache_path: Path, entity_name: str, symbol: str) -> dict[str, Any]:
    cache = load_ipo_cache(cache_path)
    dismissed: dict[str, list[str]] = cache.setdefault("dismissed_matches", {})
    sym_norm = symbol.strip().upper()
    bucket = dismissed.setdefault(entity_name, [])
    if sym_norm not in bucket:
        bucket.append(sym_norm)
    save_ipo_cache(cache_path, cache)
    return {
        "status": "OK",
        "entity": entity_name,
        "dismissed_symbol": sym_norm,
        "all_dismissed_for_entity": bucket,
    }


def _find_mentioned_unlisted(
    watchlist_entries: list[dict[str, Any]],
    news_texts: list[str],
) -> set[str]:
    if not news_texts or not watchlist_entries:
        return set()
    joined = "\n".join(news_texts).lower()
    hit_names: set[str] = set()
    for entry in watchlist_entries:
        name = entry.get("name", "")
        terms = [name] + list(entry.get("aliases") or [])
        for t in terms:
            tl = t.strip().lower()
            if not tl:
                continue
            if tl.isascii() and len(tl) <= 3:
                if re.search(rf"\b{re.escape(tl)}\b", joined):
                    hit_names.add(name)
                    break
            elif tl in joined:
                hit_names.add(name)
                break
    return hit_names


def run_watchlist_ipo_check(
    opener: urllib.request.OpenerDirector,
    cfg: dict[str, Any],
    state_dir: Path,
    mode: str,
    now_utc: datetime,
    news_texts: list[str] | None = None,
    force: bool = False,
    timeout: float = 6.0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    Zero-latency-overhead IPO monitor:
      - midday mode: NEVER makes network calls (cache-only).
      - premarket/postmarket:
          * full scan every `full_scan_ttl_days` (default 7 days) or when `force=True`
          * otherwise, only checks unlisted entities mentioned in today's news if
            their last check is older than `hit_recheck_hours` (default 24h)
      - Filters out previously dismissed false positives (`dismissed_matches`).
    """
    watchlist_entries: list[dict[str, Any]] = cfg.get("unlisted_watchlist") or []
    ipo_cfg: dict[str, Any] = cfg.get("ipo_check_settings") or {}
    full_scan_ttl_days = int(ipo_cfg.get("full_scan_ttl_days", 7))
    hit_recheck_hours = int(ipo_cfg.get("hit_recheck_hours", 24))

    cache_path = state_dir / "ipo_check_cache.json"
    cache = load_ipo_cache(cache_path)
    entities_cache: dict[str, Any] = cache.setdefault("entities", {})
    dismissed: dict[str, list[str]] = cache.setdefault("dismissed_matches", {})

    if not watchlist_entries:
        return [], {"action": "disabled_empty_watchlist", "checked_count": 0}

    last_full = _parse_iso(cache.get("last_full_scan_utc"))
    full_scan_due = (
        force
        or last_full is None
        or (now_utc - last_full) >= timedelta(days=full_scan_ttl_days)
    )

    to_check: list[dict[str, Any]] = []
    action = "cache_only"
    mentioned_names = _find_mentioned_unlisted(watchlist_entries, news_texts or [])

    if mode == "midday" and not force:
        action = "midday_cache_only"
    elif full_scan_due:
        to_check = list(watchlist_entries)
        action = "full_scan"
    elif mentioned_names:
        for entry in watchlist_entries:
            name = entry.get("name", "")
            if name not in mentioned_names:
                continue
            prev_ts = _parse_iso((entities_cache.get(name) or {}).get("last_checked_utc"))
            if prev_ts is None or (now_utc - prev_ts) >= timedelta(hours=hit_recheck_hours):
                to_check.append(entry)
        action = "hit_triggered_scan" if to_check else "cache_hit_fresh"
    else:
        action = "cache_fresh_no_hit"

    errors: list[str] = []
    if to_check:
        def _worker(entry: dict[str, Any]) -> tuple[str, list[dict[str, Any]], list[str]]:
            name = entry["name"]
            queries = list(entry.get("search_queries") or [name])
            markets = list(entry.get("markets") or ["CN", "HK", "US"])
            match_terms = list(entry.get("match_terms") or [name])
            cands, errs = lookup_company(
                opener,
                queries=queries,
                markets=markets,
                match_terms=match_terms,
                strict=True,
                timeout=timeout,
            )
            return name, cands, errs

        with concurrent.futures.ThreadPoolExecutor(max_workers=min(8, len(to_check))) as pool:
            futs = [pool.submit(_worker, e) for e in to_check]
            succeeded_entities = 0
            for fut in concurrent.futures.as_completed(futs):
                ent_name, cands, errs = fut.result()
                if not errs or cands:
                    entities_cache[ent_name] = {
                        "last_checked_utc": now_utc.isoformat(),
                        "candidates": cands,
                    }
                    succeeded_entities += 1
                errors.extend(errs)

        if action == "full_scan" and succeeded_entities >= max(1, (len(to_check) + 1) // 2):
            cache["last_full_scan_utc"] = now_utc.isoformat()
        if succeeded_entities > 0:
            save_ipo_cache(cache_path, cache)

    alerts: list[dict[str, Any]] = []
    entry_by_name = {e.get("name", ""): e for e in watchlist_entries}
    for ent_name, entry in entry_by_name.items():
        rec = entities_cache.get(ent_name) or {}
        raw_cands = rec.get("candidates") or []
        ignored_syms = {s.upper() for s in (dismissed.get(ent_name) or [])}
        active_cands = [c for c in raw_cands if str(c.get("symbol", "")).upper() not in ignored_syms]
        if active_cands:
            alerts.append(
                {
                    "entity": ent_name,
                    "segment": entry.get("segment", ""),
                    "checked_at_utc": rec.get("last_checked_utc", ""),
                    "mentioned_in_current_run": ent_name in mentioned_names,
                    "candidates": active_cands,
                    "note": "Verify this is the target AI company (not a namesake), then update industry_map.md & watchlist.json; or dismiss false positive via check_ipo.py --dismiss.",
                }
            )

    meta = {
        "action": action,
        "watchlist_size": len(watchlist_entries),
        "checked_count": len(to_check),
        "checked_entities": [e["name"] for e in to_check],
        "mentioned_unlisted": sorted(mentioned_names),
        "alerts_count": len(alerts),
        "last_full_scan_utc": cache.get("last_full_scan_utc", ""),
        "errors": errors[:5],
    }
    return alerts, meta


def main() -> int:
    parser = argparse.ArgumentParser(
        description="ai-wire: Look up CN/HK/US stock listings for AI companies or check unlisted watchlist."
    )
    parser.add_argument(
        "--lookup",
        type=str,
        default=None,
        help="Ad-hoc lookup for a company name (Chinese or English) across CN/HK/US equities.",
    )
    parser.add_argument(
        "--markets",
        type=str,
        default="CN,HK,US",
        help="Comma-separated markets for --lookup (default: CN,HK,US).",
    )
    parser.add_argument(
        "--check-watchlist",
        action="store_true",
        help="Run watchlist IPO check (respects TTL cache unless --force is passed).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Ignore TTL cache when running --check-watchlist.",
    )
    parser.add_argument(
        "--dismiss",
        nargs=2,
        metavar=("ENTITY", "SYMBOL"),
        default=None,
        help="Dismiss a verified false-positive namesake match (e.g. --dismiss 智元机器人 300000.SZ).",
    )
    parser.add_argument("--proxy", type=str, default=None, help="Optional HTTP/SOCKS proxy URL.")
    parser.add_argument("--config", type=str, default=None, help="Optional watchlist.json path.")
    parser.add_argument("--state-dir", type=str, default=None, help="Optional state directory.")
    args = parser.parse_args()

    skill_dir = get_skill_dir()
    cfg_path = resolve_config_path(skill_dir, args.config)
    state_dir = resolve_state_dir(skill_dir, args.state_dir)
    cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    proxy_url = args.proxy or cfg.get("proxy") or None

    if args.dismiss:
        res = dismiss_false_positive(state_dir / "ipo_check_cache.json", args.dismiss[0], args.dismiss[1])
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    opener = build_opener(proxy_url)

    if args.lookup:
        markets = [m.strip().upper() for m in args.markets.split(",") if m.strip()]
        cands, errs = lookup_company(
            opener,
            queries=[args.lookup],
            markets=markets,
            strict=False,
            timeout=8.0,
        )
        out = {
            "query": args.lookup,
            "markets": markets,
            "candidates": cands,
            "errors": errs,
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if args.check_watchlist:
        now_utc = datetime.now(tz=UTC)
        alerts, meta = run_watchlist_ipo_check(
            opener=opener,
            cfg=cfg,
            state_dir=state_dir,
            mode="premarket",
            now_utc=now_utc,
            force=args.force,
            timeout=8.0,
        )
        print(json.dumps({"ipo_check": meta, "ipo_alerts": alerts}, ensure_ascii=False, indent=2))
        return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
