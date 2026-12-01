"""AegisWatch eklentisi (dw_plus.py) - domain_watch_app.py ile aynı klasöre koyun."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from difflib import SequenceMatcher
import html as html_lib
import json
import os
from pathlib import Path
import re
import socket as _s
import ssl
import threading
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, quote, quote_plus, unquote, urljoin, urlparse
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener, urlopen

import domain_watch as dw


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_ctx = ssl.create_default_context()
_ctx.check_hostname, _ctx.verify_mode = False, ssl.CERT_NONE
_opener = build_opener(_NoRedirect, HTTPSHandler(context=_ctx))

_META = re.compile(
    r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]*content=["\'][^"\']*?url\s*=\s*([^"\'>\s]+)',
    re.I,
)
_JS = [
    re.compile(p, re.I)
    for p in (
        r'location(?:\.href)?\s*=\s*["\']([^"\']+)["\']',
        r'location\.(?:replace|assign)\(\s*["\']([^"\']+)["\']',
        r'window\.open\(\s*["\']([^"\']+)["\']',
    )
]
_LURE_RX = re.compile(
    r"(giris|giriş|kayit|kayıt|uyelik|üyelik|guncel|güncel|adres|tikla|tıkla|login|destek|support|resmi|official|kampanya|bonus|hesap|account|odeme|ödeme|indir|apk|whatsapp|canli|canlı|dogrula|doğrula|sponsor|reklam|yeni|gunceladres|günceladres|mobil|vip)",
    re.I,
)
_TITLE_RX = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)
_PASS_RX = re.compile(r'<input[^>]+type=["\']?password["\']?', re.I)
_FORM_ACTION_RX = re.compile(r'<form[^>]+action=["\']([^"\']*)["\']', re.I)


def is_com_domain(d):
    h = str(d or "").strip().lower().removeprefix("www.")
    return bool(h) and h.endswith(".com")


def host_of(url):
    return (urlparse(url if "://" in str(url) else "https://" + str(url)).hostname or "").lower().removeprefix("www.")


def in_own(host, own):
    return any(host == o or host.endswith("." + o) for o in own)


def split_brand_and_num(brand_or_domain):
    raw = str(brand_or_domain or "").strip().lower().removeprefix("www.")
    if "." in raw:
        raw = raw.split(".")[0]
    raw = re.sub(r"[^a-z0-9-]", "", raw)
    m = re.match(r"^([a-z][a-z0-9-]*?)([0-9]{1,6})$", raw)
    if m:
        stem = m.group(1).rstrip("-") or raw
        return stem, m.group(2)
    return raw, ""


def auto_keywords_from_target(domain_or_url, brand="", depth=2):
    h = host_of(domain_or_url) if domain_or_url else ""
    b_raw = (brand or "").strip().lower()
    if not b_raw and h:
        b_raw, _ = dw.split_domain(h)
        b_raw = b_raw.split(".")[-1]
    stem, num = split_brand_and_num(b_raw or h)
    roots = [x for x in (stem, b_raw) if x]
    suffixes = [
        "giriş", "güncel giriş", "yeni giriş", "güncel adres", "yeni adres",
        "giriş adresi", "kayıt", "üyelik", "tıkla giriş", "hemen giriş",
        "kesintisiz giriş", "güncel link", "mobil giriş", "destek", "canlı destek",
    ]
    if depth >= 2:
        suffixes += ["resmi site", "şifre yenileme", "apk", "indir", "vip", "2026"]
    if depth >= 3:
        suffixes += ["direkt giriş", "son adres", "müşteri hizmetleri", "whatsapp", "telegram"]

    out = []
    for r in dict.fromkeys(roots):
        out.append(r)
        if num:
            out.append(f"{r} {num}")
            out.append(f"{r}{num}")
            try:
                nv = int(num)
                for d in (-2, -1, 1, 2):
                    if nv + d > 0:
                        out.append(f"{r} {nv + d}")
                        out.append(f"{r}{nv + d}")
            except ValueError:
                pass
        for s in suffixes:
            out.append(f"{r} {s}")
            if num and s in ("giriş", "güncel giriş", "yeni adres", "kayıt"):
                out.append(f"{r}{num} {s}")
    cap = {1: 18, 2: 40, 3: 75}[max(1, min(3, int(depth)))]
    return list(dict.fromkeys(k.strip() for k in out if k.strip()))[:cap]


def _clean_url(href):
    if not href:
        return None
    href = html_lib.unescape(str(href).strip())
    if "uddg=" in href:
        qs = parse_qs(urlparse(href).query)
        if "uddg" in qs:
            href = unquote(qs["uddg"][0])
    elif "/RU=" in href:
        try:
            href = unquote(href.split("/RU=")[1].split("/RK=")[0])
        except Exception:
            return None
    p = urlparse(href if "://" in href else "https://" + href)
    if p.scheme not in ("http", "https") or not p.hostname or "." not in p.hostname:
        return None
    return f"{p.scheme}://{p.hostname.lower()}{p.path or '/'}" + (f"?{p.query}" if p.query else "")


def _host_ip(hostname):
    if not hostname:
        return ""
    try:
        infos = _s.getaddrinfo(hostname, None, type=_s.SOCK_STREAM)
        return sorted({i[4][0].split("%")[0] for i in infos})[0] if infos else ""
    except Exception:
        return ""


def load_fake_samples(path):
    p = Path(path)
    if not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_fake_samples(path, raw_lines, own_domains=()):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    existing = load_fake_samples(p)
    by_key = {}
    for item in existing:
        if isinstance(item, dict) and item.get("url"):
            by_key[item["url"].lower()] = item

    own_set = {str(o).lower().removeprefix("www.") for o in (own_domains or ()) if o}
    added = 0
    for line in raw_lines or ():
        s = str(line or "").strip()
        if not s or " " in s:
            continue
        clean = _clean_url(s) or (s if "://" in s else "http://" + s)
        h = host_of(clean)
        if not h or "." not in h or in_own(h, own_set):
            continue
        ch = trace(clean)
        final_u = ch[-1]["url"] if ch else clean
        final_h = host_of(final_u) or h
        kind = "fake_redirect" if (final_h and final_h != h) else "fake_site"
        key = clean.lower()
        if key not in by_key:
            added += 1
        by_key[key] = {
            "url": clean,
            "domain": h,
            "final_url": final_u,
            "final_domain": final_h,
            "kind": kind,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

    merged = list(by_key.values())[-500:]
    p.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    return merged, added


def learned_queries(samples, brand="", depth=2):
    stem, _ = split_brand_and_num(brand)
    b = (stem or brand or "").strip().lower()
    out = []
    for item in (samples or [])[-120:]:
        if not isinstance(item, dict):
            continue
        for dom in (item.get("domain"), item.get("final_domain")):
            d = str(dom or "").lower().removeprefix("www.")
            if not d or "." not in d:
                continue
            lbl, _ = dw.split_domain(d)
            root = re.sub(r"[-_]?[0-9]+$", "", lbl).strip("-_")
            if root and len(root) >= 2:
                out.append(f"{root} giriş")
                out.append(f"{root} kayıt")
                out.append(f"{root} güncel adres")
                out.append(f"{root} yönlendirme")
                if b and b not in root:
                    out.append(f"{b} {root}")
                    out.append(f'"{root}" {b}')
        u = str(item.get("final_url") or item.get("url") or "")
        path_parts = [seg for seg in re.split(r"[/_\-?=&]+", urlparse(u).path.lower()) if len(seg) >= 3 and seg.isalnum()]
        if b and path_parts:
            out.append(f"{b} {' '.join(path_parts[:2])}")
    cap = {1: 12, 2: 28, 3: 55}[max(1, min(3, int(depth)))]
    return list(dict.fromkeys(q.strip() for q in out if q.strip()))[:cap]


def learned_candidates(samples, brand="", own_domains=(), depth=2):
    stem, _ = split_brand_and_num(brand)
    b = (stem or brand or "").strip().lower()
    own_set = {str(o).lower().removeprefix("www.") for o in (own_domains or ()) if o}
    out = {}

    def add_dom(d):
        try:
            nd = dw.normalize_domain(d)
        except ValueError:
            return
        if is_com_domain(nd) and not in_own(nd, own_set):
            out.setdefault(nd, "learned-fake")

    for item in (samples or [])[-180:]:
        if not isinstance(item, dict):
            continue
        for dom in (item.get("domain"), item.get("final_domain")):
            d = str(dom or "").lower().removeprefix("www.")
            if not d or "." not in d:
                continue
            add_dom(d)
            lbl, _ = dw.split_domain(d)
            m_num = re.match(r"^([a-z0-9-]+?)([0-9]+)$", lbl)
            if m_num:
                s_part, num_s = m_num.group(1), m_num.group(2)
                try:
                    n_val = int(num_s)
                    for delta in (-3, -2, -1, 1, 2, 3):
                        if n_val + delta > 0:
                            add_dom(f"{s_part}{n_val + delta}.com")
                except ValueError:
                    pass
            for n_s in ("1", "2", "3", "4", "5", "2026", "giris", "kayit", "guncel", "vip"):
                if not lbl.endswith(n_s):
                    add_dom(f"{lbl}{n_s}.com")
                    add_dom(f"{lbl}-{n_s}.com")
            m_sep = re.match(r"^([a-z0-9]+)[-_]([a-z0-9-]+)$", lbl)
            if m_sep:
                left, right = m_sep.group(1), m_sep.group(2)
                add_dom(f"{left}{right}.com")
                add_dom(f"{right}-{left}.com")
                if b and b not in lbl:
                    add_dom(f"{b}-{right}.com")
                    add_dom(f"{b}{right}.com")
                    add_dom(f"{right}-{b}.com")
            if b and b not in lbl and len(lbl) >= 2:
                add_dom(f"{b}-{lbl}.com")
                add_dom(f"{b}{lbl}.com")

    cap = {1: 250, 2: 700, 3: 1500}[max(1, min(3, int(depth)))]
    return dict(list(out.items())[:cap])


def trace_detailed(url, max_hops=10, timeout=6, allow_private=False):
    clean = _clean_url(url)
    if not clean:
        h = host_of(url)
        return [{"url": str(url), "host": h, "ip": _host_ip(h) if allow_private else "", "how": "invalid", "status": 0}]
    url = clean
    chain, seen, how = [], set(), "start"
    for _ in range(max_hops):
        p = urlparse(url)
        h = host_of(url)
        ip = ""
        is_pub = bool(p.hostname) and (allow_private or dw._public_host(p.hostname))
        if is_pub:
            ip = _host_ip(p.hostname)
        entry = {"url": url, "host": h, "ip": ip, "how": how, "status": 0}
        chain.append(entry)
        if p.scheme not in ("http", "https") or not p.hostname or not is_pub:
            entry["how"] = "blocked"
            break
        if url in seen:
            entry["how"] = "loop"
            break
        seen.add(url)
        body, nxt = "", None
        try:
            req = Request(
                url,
                headers={
                    "User-Agent": dw.UA,
                    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
                    "Referer": "https://www.google.com/",
                },
            )
            r = _opener.open(req, timeout=timeout)
            entry["status"] = getattr(r, "status", 200) or 200
            body = r.read(120_000).decode("utf-8", "replace")
        except
