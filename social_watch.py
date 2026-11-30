"""Telegram, X (Twitter) ve Sponsorlu Reklam Sahte Hesap / Yönlendirme Eklentisi (social_watch.py)."""
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
import re
from urllib.parse import quote_plus, urlparse
from urllib.request import Request, urlopen

import domain_watch as dw
import dw_plus as dp

SOCIAL_SUFFIXES = [
    "", "giris", "giriş", "resmi", "official", "destek", "support",
    "yardim", "canli", "kampanya", "bonus", "vip", "tr", "turkiye",
    "yeni", "guncel", "duyuru", "haber", "iletisim", "bot",
]

_TG_HOSTS = ("t.me", "telegram.me", "telegram.dog")
_X_HOSTS = ("x.com", "twitter.com", "mobile.twitter.com")
_RESERVED_TG = {"s", "joinchat", "addstickers", "proxy", "socks", "share", "iv", "login", "blog", "apps"}
_RESERVED_X = {"home", "explore", "search", "login", "signup", "i", "intent", "share", "hashtag", "settings", "privacy", "tos"}


def normalize_social_handle(raw, platform):
    val = str(raw or "").strip()
    if not val:
        return ""
    val = val.lstrip("@").strip()
    if "://" in val or "/" in val:
        p = urlparse(val if "://" in val else "https://" + val)
        host = (p.hostname or "").lower().removeprefix("www.")
        parts = [seg for seg in p.path.split("/") if seg]
        if platform == "telegram" and any(host == h or host.endswith("." + h) for h in _TG_HOSTS):
            if parts and parts[0].lower() == "s" and len(parts) > 1:
                val = parts[1]
            elif parts:
                val = parts[0]
        elif platform == "twitter" and any(host == h or host.endswith("." + h) for h in _X_HOSTS):
            if parts:
                val = parts[0]
    val = re.sub(r"[^a-zA-Z0-9_]", "", val).lower()
    return val


def parse_official_handles(raw_text, platform):
    out = set()
    for chunk in re.split(r"[\s,;]+", str(raw_text or "")):
        h = normalize_social_handle(chunk, platform)
        if h:
            out.add(h)
    return out


def extract_social_info(url):
    p = urlparse(url if "://" in url else "https://" + url)
    host = (p.hostname or "").lower().removeprefix("www.")
    parts = [seg for seg in p.path.split("/") if seg]
    if any(host == h or host.endswith("." + h) for h in _TG_HOSTS):
        if not parts:
            return None
        first = parts[0].lower()
        if first == "s" and len(parts) > 1:
            handle = parts[1].lower()
        elif first.startswith("+") or first == "joinchat":
            handle = parts[0]
        elif first in _RESERVED_TG:
            return None
        else:
            handle = parts[0].lower()
        return {"platform": "telegram", "handle": handle, "canonical_url": f"https://t.me/{handle}"}

    if any(host == h or host.endswith("." + h) for h in _X_HOSTS):
        if not parts:
            return None
        first = parts[0].lower()
        if first in _RESERVED_X:
            return None
        return {"platform": "twitter", "handle": first, "canonical_url": f"https://x.com/{first}"}
    return None


def _fetch_social_page(url, timeout=6):
    try:
        req = Request(
            url,
            headers={
                "User-Agent": dw.UA,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
            },
        )
        with urlopen(req, timeout=timeout) as r:
            return r.read(180_000).decode("utf-8", "replace")
    except Exception:
        return ""


def inspect_telegram_profile(handle):
    html = _fetch_social_page(f"https://t.me/{handle}")
    if not html:
        return {"exists": False, "title": "", "desc": "", "external_links": []}
    m_title = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']*)["\']', html, re.I)
    m_desc = re.search(r'<meta[^>]+property=["\']og:description["\'][^>]+content=["\']([^"\']*)["\']', html, re.I)
    title = (m_title.group(1) if m_title else "").strip()
    desc = (m_desc.group(1) if m_desc else "").strip()
    exists = bool(title and not title.lower().startswith("telegram: contact @")) or ("tgme_page_extra" in html)
    ext = []
    for href in re.findall(r'href=["\'](https?://[^"\']+)["\']', html, re.I):
        h = (urlparse(href).hostname or "").lower().removeprefix("www.")
        if h and not any(h == t or h.endswith("." + t) for t in _TG_HOSTS + ("telegram.org",)):
            ext.append(href)
    return {
        "exists": exists,
        "title": title,
        "desc": desc,
        "external_links": list(dict.fromkeys(ext))[:6],
    }


def build_social_queries(brand, keywords, depth=2):
    b = (brand or "").strip().lower()
    terms = [b] if b else []
    for kw in keywords:
        k = re.sub(r"\s+", " ", str(kw or "").strip())
        if not k:
            continue
        if b and b not in k.lower():
            terms.append(f"{b} {k}")
        else:
            terms.append(k)
    terms = list(dict.fromkeys(terms))[: (3 if depth == 1 else 6 if depth == 2 else 10)]

    queries = []
    for t in terms:
        queries.extend([
            f'site:t.me "{t}"',
            f'site:telegram.me "{t}"',
            f'site:x.com "{t}"',
            f'site:twitter.com "{t}"',
            f'"{t}" telegram resmi giriş',
            f'"{t}" twitter x resmi giriş',
        ])
    if b:
        queries.extend([
            f'site:facebook.com/ads/library "{b}"',
            f'site:adstransparency.google.com "{b}"',
            f'"{b}" sponsorlu giriş adresi',
        ])
    cap = {1: 14, 2: 28, 3: 48}[max(1, min(3, int(depth)))]
    return list(dict.fromkeys(queries))[:cap]


def generate_handle_candidates(brand, keywords, official_tg, official_x, depth=2):
    b = re.sub(r"[^a-z0-9]", "", dp.fold(brand or ""))
    if not b:
        return []
    tokens = list(SOCIAL_SUFFIXES[: (8 if depth == 1 else 14 if depth == 2 else len(SOCIAL_SUFFIXES))])
    for kw in keywords:
        for w in re.split(r"[\s,;/|_-]+", dp.fold(kw)):
            w = re.sub(r"[^a-z0-9]", "", w)
            if len(w) >= 2 and w != b:
                tokens.append(w)
    tokens = list(dict.fromkeys(tokens))[:24]

    handles = set()
    for t in tokens:
        if not t:
            handles.add(b)
            continue
        handles.update({f"{b}{t}", f"{b}_{t}", f"{t}{b}", f"{t}_{b}"})

    cands = []
    for h in sorted(handles):
        if len(h) < 4 or len(h) > 32:
            continue
        if h not in official_tg:
            cands.append(("telegram", h, f"https://t.me/{h}"))
        if h not in official_x:
            cands.append(("twitter", h, f"https://x.com/{h}"))
    return cands[: (24 if depth == 1 else 48 if depth == 2 else 80)]


def classify_social_hit(item, brand, official_tg, official_x, own_domains):
    info = extract_social_info(item.get("url", ""))
    if not info:
        return None
    plat = info["platform"]
    handle = info["handle"]
    official_set = official_tg if plat == "telegram" else official_x
    b = re.sub(r"[^a-z0-9]", "", dp.fold(brand or ""))
    h_clean = re.sub(r"[^a-z0-9]", "", dp.fold(handle))
    sim = SequenceMatcher(None, b, h_clean).ratio() if (b and h_clean) else 0.0
    title = item.get("title") or f"@{handle}"
    desc = item.get("desc") or ""
    ext_links = item.get("external_links") or []
    combined = dp.fold(f"{handle} {title} {desc}")
    brand_in = bool(b and (b in h_clean or b in combined))
    lure_in = bool(dp._LURE_RX.search(combined))

    if handle in official_set:
        status, risk, label = "safe", 0, f"RESMİ {plat.upper()} HESABI"
        reason = f"@{handle} girdiğiniz resmi {plat} hesabı ile eşleşiyor."
    elif brand_in or sim >= 0.62:
        outside_links = [
            u for u in ext_links
            if not dp.in_own((urlparse(u).hostname or "").lower().removeprefix("www."), own_domains)
        ]
        risk = 86 if (b and b in h_clean) else 76
        if lure_in:
            risk += 6
        if outside_links:
            risk += 6
        risk = min(98, risk)
        status = "danger"
        label = "SAHTE TELEGRAM HESABI / KANALI" if plat == "telegram" else "SAHTE X (TWITTER) HESABI"
        reason = f"@{handle} hesabı '{brand}' markasını taklit ediyor (benzerlik: %{int(sim * 100)})."
        if outside_links:
            reason += f" Profil/kanal içinde harici yönlendirme linki tespit edildi: {outside_links[0]}"
    else:
        status, risk, label = "warning", 42, f"ŞÜPHELİ {plat.upper()} SONUCU"
        reason = f"@{handle} hesabı arama sorgularında marka ile birlikte geçti; manuel kontrol önerilir."

    return {
        "platform": plat,
        "handle": handle,
        "url": info["canonical_url"],
        "source_url": item.get("url", info["canonical_url"]),
        "title": title,
        "desc": desc[:220],
        "source": item.get("source", "web"),
        "keyword": item.get("keyword", ""),
        "status": status,
        "risk": risk,
        "label": label,
        "reason": reason,
        "external_links": ext_links,
    }


def scan_social_and_ads(brand, keywords, search_fn, official_tg_raw="", official_x_raw="", own_domains=(), depth=2):
    official_tg = parse_official_handles(official_tg_raw, "telegram")
    official_x = parse_official_handles(official_x_raw, "twitter")
    queries = build_social_queries(brand, keywords, depth=depth)

    raw_hits = []
    with ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(search_fn, q, 10): q for q in queries}
        for fut, q in futs.items():
            try:
                for it in fut.result() or []:
                    it["keyword"] = q
                    raw_hits.append(it)
            except Exception:
                pass

    social_by_key = {}
    ad_or_redirect_hits = []

    for it in raw_hits:
        u = it.get("url", "")
        info = extract_social_info(u)
        if info:
            key = (info["platform"], info["handle"])
            social_by_key.setdefault(key, {**it, "url": info["canonical_url"]})
        else:
            ad_or_redirect_hits.append(it)

    cand_handles = generate_handle_candidates(brand, keywords, official_tg, official_x, depth=depth)
    tg_cands = [h for plat, h, _ in cand_handles if plat == "telegram"][:24]

    def _probe_tg(h):
        prof = inspect_telegram_profile(h)
        if prof["exists"]:
            return {
                "title": prof["title"] or f"@{h}",
                "desc": prof["desc"],
                "url": f"https://t.me/{h}",
                "source": "telegram-probe",
                "keyword": "kullanıcı-adı-taraması",
                "external_links": prof["external_links"],
            }
        return None

    with ThreadPoolExecutor(max_workers=8) as ex:
        for res in ex.map(_probe_tg, tg_cands):
            if res:
                info = extract_social_info(res["url"])
                if info:
                    social_by_key[(info["platform"], info["handle"])] = res

    for (plat, handle), item in list(social_by_key.items()):
        if plat == "telegram" and "external_links" not in item:
            prof = inspect_telegram_profile(handle)
            if prof["title"]:
                item["title"] = prof["title"]
            if prof["desc"]:
                item["desc"] = prof["desc"]
            item["external_links"] = prof["external_links"]

    social_accounts = []
    discovered_external_urls = []
    for item in social_by_key.values():
        classified = classify_social_hit(item, brand, official_tg, official_x, own_domains)
        if classified:
            social_accounts.append(classified)
            if classified["status"] == "danger":
                for ext in classified.get("external_links") or []:
                    discovered_external_urls.append({
                        "title": f"Sahte Telegram (@{classified['handle']}) yönlendirme linki",
                        "url": ext,
                        "source": "telegram-bio-link",
                        "keyword": f"@{classified['handle']}",
                    })

    social_accounts.sort(key=lambda x: (-x["risk"], x["platform"], x["handle"]))
    return {
        "social_accounts": social_accounts,
        "extra_web_hits": ad_or_redirect_hits + discovered_external_urls,
        "official_tg": sorted(official_tg),
        "official_x": sorted(official_x),
    }
