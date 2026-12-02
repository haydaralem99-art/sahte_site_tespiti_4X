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

LOCKED_TARGETS = {
    "maltcasino": {
        "official_url": "https://maltcasino1749.com/tr",
        "official_domain": "maltcasino1749.com",
        "known_domains": ["maltcasino1749.com"],
        "bridge_urls": ["https://fnmn.io/maltcasinogiris0"],
        "num_hint": 1749,
        "extra_terms": ["maltcasino tr", "maltcasino1749", "maltcasinogiris0", "maltcasino kayıt", "maltcasino giriş"],
    },
    "dumanbet": {
        "official_url": "https://dumanbet1005.com/tr/",
        "official_domain": "dumanbet1005.com",
        "known_domains": ["dumanbet1005.com"],
        "bridge_urls": [],
        "num_hint": 1005,
        "extra_terms": ["dumanbet tr", "dumanbet1005", "dumanbet kayıt", "dumanbet giriş", "dumanbet güncel"],
    },
    "sekabet": {
        "official_url": "https://sekabet5567.com/tr",
        "official_domain": "sekabet5567.com",
        "known_domains": ["sekabet5567.com", "sekabet5566.com"],
        "bridge_urls": [],
        "num_hint": 5567,
        "extra_terms": ["sekabet tr", "sekabet5567", "sekabet kayıt", "sekabet giriş", "sekabet yeni adres"],
    },
    "pinbahis": {
        "official_url": "https://pinbahis1023.com/tr/",
        "official_domain": "pinbahis1023.com",
        "known_domains": ["pinbahis1023.com"],
        "bridge_urls": [],
        "num_hint": 1023,
        "extra_terms": ["pinbahis tr", "pinbahis1023", "pinbahis kayıt", "pinbahis giriş", "pinbahis güncel"],
    },
    "asyabahis": {
        "official_url": "https://asyabahis1314.com/tr",
        "official_domain": "asyabahis1314.com",
        "known_domains": ["asyabahis1314.com"],
        "bridge_urls": [],
        "num_hint": 1314,
        "extra_terms": ["asyabahis tr", "asyabahis1314", "asyabahis kayıt", "asyabahis giriş", "asyabahis güncel"],
    },
    "olabahis": {
        "official_url": "https://olabahis800.com/",
        "official_domain": "olabahis800.com",
        "known_domains": ["olabahis800.com"],
        "bridge_urls": [],
        "num_hint": 800,
        "extra_terms": ["olabahis800", "olabahis kayıt", "olabahis giriş", "olabahis güncel", "olabahis yeni adres"],
    },
}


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


def get_priority_profile(domain_or_brand):
    stem, _ = split_brand_and_num(domain_or_brand)
    return LOCKED_TARGETS.get(stem, {})


def locked_allowed_brands():
    return set(LOCKED_TARGETS.keys())


def is_in_locked_scope(domain_or_brand, target_brand=""):
    stem, _ = split_brand_and_num(domain_or_brand)
    if target_brand:
        t_stem, _ = split_brand_and_num(target_brand)
        return stem == t_stem
    return stem in LOCKED_TARGETS


def truncated_root_variants(stem):
    s = re.sub(r"[^a-z0-9]", "", (stem or "").lower())
    if len(s) < 5:
        return []
    out = []
    # Son harfi eksiltilmiş kök (ör. sekabet -> sekabe)
    out.append(s[:-1])
    # Ortadan tek harf eksiltilmiş kökler (ör. sekabet -> sekbet veya sekaet)
    for idx in range(2, len(s) - 1):
        cand = s[:idx] + s[idx + 1:]
        if len(cand) >= 4:
            out.append(cand)
    return list(dict.fromkeys(x for x in out if x and x != s))[:6]


def auto_keywords_from_target(domain_or_url, brand="", depth=2):
    h = host_of(domain_or_url) if domain_or_url else ""
    b_raw = (brand or "").strip().lower()
    if not b_raw and h:
        b_raw, _ = dw.split_domain(h)
        b_raw = b_raw.split(".")[-1]
    stem, num = split_brand_and_num(b_raw or h)
    prof = LOCKED_TARGETS.get(stem, {})
    if not num and prof.get("num_hint"):
        num = str(prof["num_hint"])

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

    out = list(prof.get("extra_terms", []))
    for r in dict.fromkeys(roots):
        out.append(r)
        if num:
            out.append(f"{r} {num}")
            out.append(f"{r}{num}")
            try:
                nv = int(num)
                back_span = 6 if prof else 3
                fwd_span = 20 if prof else 8
                for d in range(-back_span, fwd_span + 1):
                    if d != 0 and nv + d > 0:
                        out.append(f"{r} {nv + d}")
                        out.append(f"{r}{nv + d}")
            except ValueError:
                pass
        for s in suffixes:
            out.append(f"{r} {s}")
            if num and s in ("giriş", "güncel giriş", "yeni adres", "kayıt"):
                out.append(f"{r}{num} {s}")

    # Eksik/bozuk köklü arama sorguları (ör. "sekabe giriş", "sekbet giriş")
    if stem:
        for tr_root in truncated_root_variants(stem):
            out.append(f"{tr_root} giriş")
            out.append(f"{tr_root} güncel giriş")
            out.append(f"{tr_root} yeni adres")
            if depth >= 2:
                out.append(f"{tr_root} giriş {stem}")

    cap = {1: 36, 2: 76, 3: 130}[max(1, min(3, int(depth)))]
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
                    for delta in (-5, -4, -3, -2, -1, 1, 2, 3, 4, 5, 10):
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
        except HTTPError as e:
            entry["status"] = e.code
            loc = e.headers.get("Location")
            if 300 <= e.code < 400 and loc:
                nxt, how = _clean_url(urljoin(url, loc)) or urljoin(url, loc), f"http{e.code}"
            else:
                try:
                    body = e.read(120_000).decode("utf-8", "replace")
                except Exception:
                    pass
        except Exception:
            entry["how"] = "error"
            break
        if not nxt:
            m = _META.search(body)
            if m:
                nxt, how = _clean_url(urljoin(url, m.group(1))) or urljoin(url, m.group(1)), "meta"
            else:
                for rx in _JS:
                    m = rx.search(body)
                    if m:
                        nxt, how = _clean_url(urljoin(url, m.group(1))) or urljoin(url, m.group(1)), "js"
                        break
        if not nxt or nxt == url:
            break
        url = nxt
    return chain


def trace(url, max_hops=10, timeout=6, allow_private=False):
    return [{"url": c["url"], "host": c["host"], "how": c["how"]} for c in trace_detailed(url, max_hops, timeout, allow_private)]


def judge(chain, own):
    hosts = [c["host"] for c in chain if c["host"]]
    start, final = (hosts[0] if hosts else ""), (hosts[-1] if hosts else "")
    return {
        "start": start,
        "final": final,
        "hops": len(chain) - 1,
        "start_trusted": in_own(start, own),
        "final_trusted": in_own(final, own),
        "outside": [h for h in dict.fromkeys(hosts) if not in_own(h, own)],
    }


def compare_target_page(target_url, orig_feat=None, brand="", timeout=5):
    p = urlparse(target_url or "")
    if p.scheme not in ("http", "https") or not p.hostname or not dw._public_host(p.hostname):
        return {}
    raw = _get_html(target_url, timeout=timeout)
    if not raw:
        return {}
    tm = _TITLE_RX.search(raw)
    title = re.sub(r"\s+", " ", html_lib.unescape(tm.group(1))).strip() if tm else ""
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_lib.unescape(raw))).strip().lower()
    has_pass = bool(_PASS_RX.search(raw))
    stem, _ = split_brand_and_num(brand)
    b = (stem or brand or "").strip().lower()
    brand_in_page = bool(b and b in text)
    forms_ext = []
    target_host = host_of(target_url)
    for fm in _FORM_ACTION_RX.finditer(raw):
        act = (fm.group(1) or "").strip()
        if act and not act.startswith("#") and not act.startswith("javascript:"):
            ah = host_of(urljoin(target_url, act))
            if ah and ah != target_host:
                forms_ext.append(ah)
    sim = 0.0
    if orig_feat and orig_feat.get("text"):
        sim = round(SequenceMatcher(None, (orig_feat.get("text") or "")[:3000].lower(), text[:3000]).ratio(), 2)
    return {
        "page_title": title[:160],
        "has_password": has_pass,
        "brand_in_page": brand_in_page,
        "content_sim": sim,
        "external_form_hosts": sorted(set(forms_ext))[:5],
    }


def record_and_diff_history(path, records):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    hist = {}
    if p.exists():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                hist = loaded
        except Exception:
            hist = {}
    now_s = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
    for rec in records or ():
        if not isinstance(rec, dict):
            continue
        key = (rec.get("domain") or rec.get("url") or "").lower().strip()
        if not key:
            continue
        cur_final = (rec.get("final_domain") or rec.get("domain") or "").lower().strip()
        cur_risk = int(rec.get("risk", rec.get("score", 0)) or 0)
        prev = hist.get(key)
        if not prev:
            rec["first_seen"] = now_s
            rec["last_seen"] = now_s
            rec["history_status"] = "YENİ KEŞİF"
        else:
            rec["first_seen"] = prev.get("first_seen") or now_s
            rec["last_seen"] = now_s
            prev_final = (prev.get("last_final_domain") or "").lower().strip()
            prev_risk = int(prev.get("last_risk", 0) or 0)
            if prev_final and cur_final and prev_final != cur_final:
                rec["history_status"] = f"YÖNLENME HEDEFi DEĞİŞTİ ({prev_final} -> {cur_final})"
                rec.setdefault("evidence", []).append(f"Önceki yönlendirme hedefi değişti: {prev_final} -> {cur_final}")
                if "why" in rec:
                    rec.setdefault("why", []).append(f"Yönlendirme hedefi değişti ({prev_final} -> {cur_final})")
                    rec["why_text"] = "; ".join(rec["why"])
            elif cur_risk >= prev_risk + 20:
                rec["history_status"] = f"RİSK ARTTI ({prev_risk} -> {cur_risk})"
            else:
                rec["history_status"] = f"TAKİPTE ({prev.get('last_seen', now_s)})"
        hist[key] = {
            "first_seen": rec["first_seen"],
            "last_seen": now_s,
            "last_final_domain": cur_final,
            "last_risk": cur_risk,
        }
    p.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")


def _attach_intel(hit, brand, j, ch_detail, evidence, page_cmp=None):
    b = (brand or "").strip()
    target_dom = hit.get("final_domain") or j["start"]
    hit["target_brand"] = b or target_dom
    hit["redirected_host"] = target_dom if (j["start"] and target_dom and j["start"] != target_dom) else ""
    hit["hops"] = j["hops"]
    hit["page_cmp"] = page_cmp or {}
    hit["route_steps"] = [
        {
            "step": idx + 1,
            "how": c.get("how", "start"),
            "url": c.get("url", ""),
            "host": c.get("host", ""),
            "ip": c.get("ip", ""),
            "status": c.get("status", 0),
        }
        for idx, c in enumerate(ch_detail or ())
    ]
    hit["evidence"] = list(dict.fromkeys(e for e in (evidence or ()) if e))
    st = hit.get("status", "safe")
    rk = int(hit.get("risk", 0) or 0)
    if st == "danger" and rk >= 85:
        hit["intel_class"] = "Kanıtlanmış / Yüksek Riskli"
    elif st == "danger" or st == "warning":
        hit["intel_class"] = "İncelenmesi Gereken"
    else:
        hit["intel_class"] = "Güvenilir / Marka Dışı"
    return hit


def verify_hit(hit, own, brand=None, saved_domains=None, orig_feat=None):
    ch_detail = trace_detailed(hit["url"])
    ch = [{"url": c["url"], "host": c["host"], "how": c["how"]} for c in ch_detail]
    j = judge(ch, own)
    hit["chain"] = [
        f'{c["how"]}: {c["url"]}' + (f' [{c["ip"]}]' if c.get("ip") else "")
        for c in ch_detail
    ]
    hit["final_domain"] = j["final"] or host_of(hit["url"])
    hit["final_url"] = ch[-1]["url"] if ch else hit["url"]
    stem, _ = split_brand_and_num(brand)
    b = (stem or brand or "").lower()
    target_dom = hit["final_domain"] or j["start"]
    saved_set = {str(d).lower().removeprefix("www.") for d in (saved_domains or ()) if d}
    matched_saved = bool((j["start"] and j["start"] in saved_set) or (target_dom and target_dom in saved_set))
    combined = f"{hit.get('title', '')} {hit.get('url', '')} {hit['final_url']} {target_dom}".lower()
    has_brand = bool(b and b in combined)
    has_lure = bool(_LURE_RX.search(combined))
    redirected_away = bool(j["start"] and j["final"] and j["start"] != j["final"] and not j["final_trusted"])
    src = str(hit.get("source", ""))
    is_ad = src.endswith("-reklam")
    is_social_bio = src == "telegram-bio-link"
    is_priority = bool(get_priority_profile(b))
    ev = []
    if hit.get("reason"):
        ev.append(hit["reason"])
    if j["hops"] > 0:
        ev.append(f"{j['hops']} adımlı yönlendirme zinciri ({j['start']} -> {target_dom})")

    page_cmp = {}
    if not j["final_trusted"] and hit.get("final_url"):
        page_cmp = compare_target_page(hit["final_url"], orig_feat=orig_feat, brand=b)
        if page_cmp.get("brand_in_page") and b:
            ev.append(f"Hedef sayfa içeriğinde sahte bahsetme / marka adı ({b}) geçiyor")
        if page_cmp.get("has_password"):
            ev.append("Hedef sayfada şifre/giriş formu tespit edildi")
        if (page_cmp.get("content_sim") or 0) >= 0.45:
            ev.append(f"Hedef sayfa içeriği orijinale %{int(page_cmp['content_sim'] * 100)} benziyor (kopya sinyali)")
        if page_cmp.get("external_form_hosts"):
            ev.append("Form gönderim hedefi farklı domain: " + ", ".join(page_cmp["external_form_hosts"]))

    is_clone_page = bool(not j["final_trusted"] and ((page_cmp.get("content_sim") or 0) >= 0.55 or (page_cmp.get("brand_in_page") and page_cmp.get("has_password"))))
    is_fake_mention = bool(not j["final_trusted"] and (has_brand or page_cmp.get("brand_in_page")) and (has_lure or page_cmp.get("external_form_hosts")))

    if j["start_trusted"] and not j["final_trusted"]:
        ev.append("Güvenilir başlangıç adresinden dış hedefe yönlenme")
        hit.update(
            status="danger",
            risk=97,
            label="SAHTE YÖNLENDİRME",
            reason=f"{j['start']} -> {target_dom} ({hit['final_url']}) yönlendirmesi tespit edildi.",
        )
    elif not j["start_trusted"] and j["final_trusted"] and j["hops"]:
        ev.append("Son hedef resmi/güvenilir domain")
        hit.update(
            status="safe",
            risk=5,
            label="ORİJİNAL SİTEYE YÖNLENİYOR",
            reason=f"{j['start']} -> {target_dom} (resmi site).",
        )
    elif matched_saved and not j["final_trusted"]:
        ev.append("Kaydedilmiş sahte örnek/yönlendirme domaini ile eşleşme")
        hit.update(
            status="danger",
            risk=97,
            label="KAYITLI SAHTE ÖRNEK / BENZERİ",
            reason=f"Önceden kaydedilen sahte site/yönlendirme kalıbıyla eşleşti: {j['start']} -> {target_dom} ({hit['final_url']}).",
        )
    elif is_clone_page:
        ev.append("Orijinal sitenin birebir/yüksek benzerlikli kopyası")
        hit.update(
            status="danger",
            risk=96,
            label="SAHTE KOPYA SİTE",
            reason=f"Orijinal site içeriğini/giriş yapısını taklit eden kopya adres: {target_dom} ({hit['final_url']}).",
        )
    elif redirected_away and (has_brand or has_lure or page_cmp.get("brand_in_page")):
        if has_brand or page_cmp.get("brand_in_page"):
            ev.append(f"Marka ({b}) bahsetmesiyle farklı hedefe yönlenme")
        if has_lure:
            ev.append("Giriş / kayıt / güncel adres tuzağı ifadesi")
        hit.update(
            status="danger",
            risk=95,
            label="SAHTE GİRİŞ YÖNLENDİRMESİ",
            reason=f"Marka/giriş çağrısı yapılan {j['start']} bağlantısı farklı siteye ({target_dom} / {hit['final_url']}) yönleniyor.",
        )
    elif is_social_bio and not j["final_trusted"]:
        ev.append("Sosyal hesap profilinden dış hedefe çıkış")
        hit.update(
            status="danger",
            risk=95,
            label="SAHTE SOSYAL YÖNLENDİRME",
            reason=f"Sahte Telegram hesabından çıkan link {target_dom} ({hit['final_url']}) adresine gidiyor.",
        )
    elif is_ad and not j["final_trusted"]:
        ev.append("Sponsorlu reklamdan dış hedefe yönlenme")
        hit.update(
            status="danger",
            risk=94,
            label="SAHTE SPONSOR REKLAM HEDEFİ",
            reason=f"Sponsorlu reklam {target_dom} ({hit['final_url']}) adresine yönleniyor.",
        )
    elif is_fake_mention:
        ev.append(f"Sayfada/başlıkta marka ({b}) geçerek kullanıcıyı dışa yönlendirme/oltalama girişimi")
        hit.update(
            status="danger",
            risk=92,
            label="SAHTE BAHSETME / YÖNLENDİRME",
            reason=f"Marka ({b}) adından bahsederek giriş/kayıt tuzağı kuran adres: {target_dom} ({hit['final_url']}).",
        )
    elif b and not j["final_trusted"] and (b in target_dom or b in hit["final_url"].lower() or page_cmp.get("brand_in_page")):
        ev.append(f"Hedef adres/sayfa içinde marka ({b}) geçiyor")
        hit.update(
            status="danger",
            risk=91 if is_priority else 89,
            label="TAKLİT HEDEF SİTE",
            reason=f"Marka ({b}) ile ilişkili taklit adres: {target_dom} ({hit['final_url']}).",
        )
    elif redirected_away:
        ev.append("Farklı alan adına yönlendirme")
        hit["risk"] = max(hit.get("risk", 0), 62)
        hit["status"] = "warning"
        hit["label"] = "DIŞ YÖNLENDİRME"
        hit["reason"] = f"{j['start']} -> {target_dom} ({hit['final_url']}) yönlendirmesi bulundu."
    if hit.get("listed") and not j["final_trusted"]:
        ev.append(f"{hit.get('source')} tehdit listesinde kayıtlı")
        hit.update(
            status="danger",
            risk=max(hit.get("risk", 0), 94),
            label="TEHDİT LİSTESİNDEKİ SİTE",
            reason=f"{hit.get('source')} listesinde kayıtlı adres: {target_dom} ({hit['final_url']}).",
        )
    return _attach_intel(hit, b or brand, j, ch_detail, ev, page_cmp=page_cmp)


_FINAL = {getattr(_s, n, None) for n in ("EAI_NONAME", "EAI_NODATA")} | {11001, 11004}


def _resolve2(d):
    try:
        d = dw.normalize_domain(d)
    except ValueError:
        return [], False
    try:
        infos = _s.getaddrinfo(d, 443, type=_s.SOCK_STREAM)
        return sorted({i[4][0].split("%")[0] for i in infos}), False
    except _s.gaierror as e:
        return [], (e.errno not in _FINAL)
    except Exception:
        return [], True


def dns_sweep(domains, workers=64, retries=2, on_progress=None):
    uniq = [d for d in dict.fromkeys(domains) if is_com_domain(d)]
    todo, res, total = uniq, {}, len(uniq)
    for attempt in range(retries + 1):
        w, retry = max(12, workers // (attempt + 1)), []
        with ThreadPoolExecutor(w) as ex:
            for k in range(0, len(todo), 350):
                chunk = todo[k:k + 350]
                for d, (ips, temp) in zip(chunk, ex.map(_resolve2, chunk)):
                    if ips:
                        res[d] = ips
                    elif temp and attempt < retries:
                        retry.append(d)
                    else:
                        res.setdefault(d, [])
                if on_progress and attempt == 0:
                    on_progress(min(k + 350, len(todo)), total)
        todo = retry
        if not todo:
            break
        time.sleep(1.2)
    return res


def cluster(ipmap, min_size=3, parked_size=25):
    by = defaultdict(list)
    for d, ips in ipmap.items():
        if not is_com_domain(d):
            continue
        for ip in ips:
            by[ip].append(d)
    return {ip: ds for ip, ds in by.items() if len(ds) >= min_size}


def apply_cluster_signals(results, clusters, parked_size=25):
    for r in results:
        for ip in filter(None, (r.get("ips") or "").split(",")):
            ds = clusters.get(ip)
            if not ds:
                continue
            if len(ds) >= parked_size:
                r.setdefault("why", []).append(f"{ip} adresinde {len(ds)} .com domain var (park/toplu barındırma olabilir)")
            else:
                r["score"] = min(100, r["score"] + 12)
                r.setdefault("why", []).append(f"Aynı IP'de ({ip}) {len(ds)} benzer .com domain: " + ", ".join(sorted(ds)[:4]))
            r["why_text"] = "; ".join(r["why"])
            break


def is_parked(html):
    return bool(dw._PARKED_RX.search(html or ""))


TEMPLATES = [
    "{k}",
    "{k} giriş",
    "{k} kayıt",
    "{k} güncel giriş",
    "{k} giriş adresi",
    "{k} yeni adres",
    "{k} resmi site",
    "{k} tıkla giriş",
    "{k} destek",
    '"{k}" giriş',
    "{k} yönlendirme",
]
EXTRA_TEMPLATES = [
    "{k}1",
    "{k}2",
    "{k}3",
    "{k} 2026",
    "{k} üyelik",
    "{k} müşteri hizmetleri",
    "{k} kampanya",
    "{k} şifre yenileme",
    "{k} apk indir",
    "{k} whatsapp hattı",
    "{k} güncel link",
    "{k} yeni giriş adresi",
    "{k} mobil giriş",
    "{k} vip giriş",
]

_NEXT, _LOCK = {}, threading.Lock()
GAP = {"Brave": 0.85, "Serper/Google": 0.2, "SearXNG": 0.35, "Mojeek": 0.9, "Bing": 0.7, "Yahoo": 0.8, "fallback": 1.0}


def _throttle(name, gap):
    with _LOCK:
        now = time.time()
        t = max(_NEXT.get(name, 0.0), now)
        _NEXT[name] = t + gap
    if t > now:
        time.sleep(t - now)


def _get_json(url, headers=None, data=None, timeout=12, retries=1):
    for i in range(retries + 1):
        try:
            req = Request(url, data=data, headers={"User-Agent": dw.UA, **(headers or {})})
            with urlopen(req, timeout=timeout) as r:
                return json.loads(r.read(3_000_000).decode("utf-8", "replace"))
        except Exception:
            if i < retries:
                time.sleep(1.5)
    return None


def _get_html(url, timeout=10):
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
            raw = r.read(1_500_000)
            return raw.decode(r.headers.get_content_charset() or "utf-8", "replace")
    except Exception:
        return ""


def brave(q, n=25, page=0):
    key = os.environ.get("BRAVE_API_KEY", "").strip()
    if not key:
        return None
    d = _get_json(
        f"https://api.search.brave.com/res/v1/web/search?q={quote_plus(q)}&count={n}&offset={page}&country=tr&search_lang=tr",
        {"X-Subscription-Token": key, "Accept": "application/json"},
    )
    return [
        {"title": x.get("title", ""), "url": _clean_url(x.get("url", "")), "source": "brave"}
        for x in ((d or {}).get("web", {}).get("results") or [])
        if _clean_url(x.get("url", ""))
    ]


def serper(q, n=25, page=0):
    key = os.environ.get("SERPER_API_KEY", "").strip()
    if not key:
        return None
    d = _get_json(
        "https://google.serper.dev/search",
        {"X-API-KEY": key, "Content-Type": "application/json"},
        json.dumps({"q": q, "gl": "tr", "hl": "tr", "num": n, "page": page + 1}).encode(),
    )
    out = [
        {"title": x.get("title", ""), "url": _clean_url(x.get("link", "")), "source": "serper"}
        for x in (d or {}).get("organic", [])
        if _clean_url(x.get("link", ""))
    ]
    out += [
        {"title": x.get("title", ""), "url": _clean_url(x.get("link", "")), "source": "serper-reklam"}
        for x in (d or {}).get("ads", [])
        if _clean_url(x.get("link", ""))
    ]
    return out


def searxng(q, n=25, page=0):
    base = os.environ.get("SEARXNG_URL", "").strip().rstrip("/")
    if not base:
        return None
    d = _get_json(f"{base}/search?q={quote_plus(q)}&format=json&language=tr-TR&pageno={page + 1}")
    out = []
    for x in ((d or {}).get("results") or [])[:n]:
        u = _clean_url(x.get("url", ""))
        if u:
            out.append({"title": x.get("title", ""), "url": u, "source": "searxng"})
    return out


def mojeek(q, n=25, page=0):
    key = os.environ.get("MOJEEK_API_KEY", "").strip()
    if not key or page:
        return None
    d = _get_json(f"https://www.mojeek.com/search?q={quote_plus(q)}&fmt=json&t={n}&api_key={quote_plus(key)}")
    return [
        {"title": x.get("title", ""), "url": _clean_url(x.get("url", "")), "source": "mojeek"}
        for x in (((d or {}).get("response") or {}).get("results") or [])
        if _clean_url(x.get("url", ""))
    ]


def bing_html(q, max_results=15):
    raw = _get_html(f"https://www.bing.com/search?q={quote_plus(q)}&setlang=tr&cc=TR")
    out = []
    for m in re.finditer(r'<li class="b_algo"[^>]*>.*?<h2><a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', raw, re.S):
        u = _clean_url(m.group(1))
        h = host_of(u or "")
        if u and h and "bing.com" not in h and "microsoft.com" not in h:
            title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html_lib.unescape(m.group(2)))).strip()
            out.append({"title": title or h, "url": u, "source": "bing"})
        if len(out) >= max_results:
            break
    return out


def yahoo_html(q, max_results=15):
    raw = _get_html(f"https://search.yahoo.com/search?p={quote_plus(q)}")
    out = []
    for m in re.finditer(r'<a[^>]*class="[^"]*ac-algo[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', raw, re.S):
        u = _clean_url(m.group(1))
        h = host_of(u or "")
        if u and h and "yahoo.com" not in h:
            title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html_lib.unescape(m.group(2)))).strip()
            out.append({"title": title or h, "url": u, "source": "yahoo"})
        if len(out) >= max_results:
            break
    return out


PROVIDERS = (
    ("BRAVE_API_KEY", "Brave", brave),
    ("SERPER_API_KEY", "Serper/Google", serper),
    ("SEARXNG_URL", "SearXNG", searxng),
    ("MOJEEK_API_KEY", "Mojeek", mojeek),
)


def active_sources():
    names = [n for env, n, _ in PROVIDERS if os.environ.get(env, "").strip()]
    names += [
        n
        for env, n in (("URLSCAN_API_KEY", "urlscan(anahtarlı)"), ("SAFEBROWSING_API_KEY", "Safe Browsing"))
        if os.environ.get(env, "").strip()
    ]
    return names + ["Bing", "DDG", "Yahoo", "Telegram/X Probe", "OpenPhish", "urlscan"]


def source_summary(hits):
    c = Counter(h.get("source", "web") for h in hits)
    return "Aktif: " + ", ".join(active_sources()) + " | Bulunan: " + (
        ", ".join(f"{k} {v}" for k, v in c.most_common()) or "yok"
    )


def build_targeted_queries(keywords, brand="", domain="", depth=2, extra_queries=()):
    stem, num = split_brand_and_num(brand or domain)
    brand_clean = (stem or brand or "").strip().lower()
    dom_clean = (domain or "").strip().lower().removeprefix("www.")
    base_terms = []
    if brand_clean:
        base_terms.append(brand_clean)
        base_terms.extend([
            f"{brand_clean} giriş", f"{brand_clean} kayıt",
            f"{brand_clean} güncel giriş", f"{brand_clean} güncel adres",
        ])
        if num:
            base_terms.append(f"{brand_clean}{num}")
            base_terms.append(f"{brand_clean} {num}")
        for tr_root in truncated_root_variants(brand_clean)[:4]:
            base_terms.append(f"{tr_root} giriş")
            base_terms.append(f"{tr_root} güncel giriş")
    if dom_clean:
        base_terms.append(dom_clean)
        base_terms.append(f'"{dom_clean}"')
    for kw in keywords:
        k = re.sub(r"\s+", " ", str(kw or "").strip())
        if not k:
            continue
        base_terms.append(k)
        if brand_clean and brand_clean not in k.lower():
            base_terms.append(f"{brand_clean} {k}")

    tpl = TEMPLATES[:6] if depth == 1 else TEMPLATES if depth == 2 else TEMPLATES + EXTRA_TEMPLATES
    cap = {1: 65, 2: 165, 3: 300}[depth]
    queries = []
    for term in dict.fromkeys(base_terms):
        for t in tpl:
            q = t.format(k=term)
            if dom_clean and f"-site:{dom_clean}" not in q and term != dom_clean and f'"{dom_clean}"' != term:
                q = f"{q} -site:{dom_clean}"
            queries.append(q)
    for eq in extra_queries or ():
        q = re.sub(r"\s+", " ", str(eq or "").strip())
        if q:
            if dom_clean and f"-site:{dom_clean}" not in q:
                q = f"{q} -site:{dom_clean}"
            queries.append(q)
    return list(dict.fromkeys(queries))[:cap]


def search_all(keywords, fallback, per_query=15, depth=2, brand="", domain="", extra_queries=()):
    depth = max(1, min(3, int(depth)))
    pages = {1: 1, 2: 1, 3: 2}[depth]
    queries = build_targeted_queries(keywords, brand=brand, domain=domain, depth=depth, extra_queries=extra_queries)
    tasks = [(q, p) for q in queries for p in range(pages)]

    def one(task):
        q, p = task
        out = []
        for env, name, fn in PROVIDERS:
            if not os.environ.get(env, "").strip():
                continue
            _throttle(name, GAP.get(name, 0.5))
            try:
                out += fn(q, n=max(per_query, 15), page=p) or []
            except Exception:
                pass
        if p == 0:
            _throttle("Bing", GAP["Bing"])
            try:
                out += bing_html(q, max_results=per_query)
            except Exception:
                pass
            _throttle("fallback", GAP["fallback"])
            try:
                out += fallback(q, max_results=per_query) or []
            except Exception:
                pass
            if len(out) < 5:
                _throttle("Yahoo", GAP["Yahoo"])
                try:
                    out += yahoo_html(q, max_results=per_query)
                except Exception:
                    pass
        for h in out:
            h["keyword"] = q
        return out

    seen, hits = set(), []
    workers = {1: 6, 2: 8, 3: 10}[depth]
    with ThreadPoolExecutor(workers) as ex:
        for res in ex.map(one, tasks):
            for h in res or []:
                u = _clean_url(h.get("url", ""))
                if not u:
                    continue
                h["url"] = u
                key = (host_of(u), urlparse(u).path)
                if key not in seen:
                    seen.add(key)
                    hits.append(h)
    return hits


def _get_text(url, headers=None, timeout=15, limit=6_000_000):
    try:
        with urlopen(Request(url, headers={"User-Agent": dw.UA, **(headers or {})}), timeout=timeout) as r:
            return r.read(limit).decode("utf-8", "replace")
    except Exception:
        return ""


_FEED = {"t": 0.0, "urls": []}


def _openphish():
    if _FEED["urls"] and time.time() - _FEED["t"] < 3600:
        return _FEED["urls"]
    urls = [u.strip() for u in _get_text("https://openphish.com/feed.txt").splitlines() if u.startswith("http")]
    if urls:
        _FEED.update(t=time.time(), urls=urls)
    return urls


def threat_feeds(brand, cap=80):
    stem, _ = split_brand_and_num(brand)
    b = (stem or brand or "").lower()
    out = []
    if len(b) >= 2:
        for u in _openphish():
            if b in u.lower():
                clean = _clean_url(u) or u
                if not is_com_domain(host_of(clean)):
                    continue
                out.append(
                    {
                        "title": host_of(clean) or "OpenPhish kaydı",
                        "url": clean,
                        "source": "openphish",
                        "keyword": "tehdit-akışı",
                        "listed": True,
                    }
                )
    key = os.environ.get("URLSCAN_API_KEY", "").strip()
    d = _get_json(
        "https://urlscan.io/api/v1/search/?q=" + quote_plus(f"page.domain:*{b}*") + "&size=100",
        {"API-Key": key} if key else None,
    )
    seen = set()
    for x in (d or {}).get("results") or []:
        pg = x.get("page") or {}
        clean = _clean_url(pg.get("url", ""))
        dom = (pg.get("domain") or host_of(clean or "")).removeprefix("www.")
        if clean and dom and is_com_domain(dom) and dom not in seen:
            seen.add(dom)
            out.append(
                {
                    "title": pg.get("title") or dom,
                    "url": clean,
                    "source": "urlscan",
                    "keyword": "tehdit-akışı",
                }
            )
    return out[:cap]


def safe_browsing(urls):
    key = os.environ.get("SAFEBROWSING_API_KEY", "").strip()
    urls = list(dict.fromkeys(u for u in urls if u))
    if not key or not urls:
        return set()
    bad = set()
    for i in range(0, len(urls), 400):
        body = {
            "client": {"clientId": "aegiswatch", "clientVersion": "2.3"},
            "threatInfo": {
                "threatTypes": ["MALWARE", "SOCIAL_ENGINEERING", "UNWANTED_SOFTWARE", "POTENTIALLY_HARMFUL_APPLICATION"],
                "platformTypes": ["ANY_PLATFORM"],
                "threatEntryTypes": ["URL"],
                "threatEntries": [{"url": u} for u in urls[i:i + 400]],
            },
        }
        d = _get_json(
            f"https://safebrowsing.googleapis.com/v4/threatMatches:find?key={quote_plus(key)}",
            {"Content-Type": "application/json"},
            json.dumps(body).encode(),
        )
        for m in (d or {}).get("matches") or []:
            bad.add((m.get("threat") or {}).get("url"))
    return bad


def apply_safe_browsing(hits, results):
    m = defaultdict(list)
    for h in hits:
        for u in (h.get("url"), h.get("final_url")):
            m[u].append(h)
    for r in results:
        m[r.get("final_url") or f"http://{r['domain']}/"].append(r)
    bad = safe_browsing(list(m))
    for u in bad:
        for o in m.get(u, []):
            if "risk" in o:
                o.update(
                    status="danger",
                    risk=98,
                    label="GOOGLE SAFE BROWSING: ZARARLI",
                    reason=f"Google Safe Browsing zararlı olarak işaretledi: {u}",
                )
            else:
                o["score"] = 100
                o.setdefault("why", []).append("Google Safe Browsing tarafından işaretlenmiş")
                o["why_text"] = "; ".join(o["why"])
    return len(bad)


_FOLD = str.maketrans("ıİşŞçÇğĞüÜöÖ", "iIsScCgGuUoO")


def fold(x):
    return x.translate(_FOLD).lower()


EXTRA_TLDS = ["com"]
CAP = {1: 1800, 2: 6000, 3: 11000}


def tld_list(depth, own_tld):
    return ["com"]


def tokens(keywords, brand, depth=1):
    stem, _ = split_brand_and_num(brand)
    t = []
    for kw in keywords:
        for w in re.split(r"[\s,;/|]+", kw.lower()):
            w = re.sub(r"[^\w-]", "", w).strip("-")
            if len(w) >= 2 and fold(w) not in (brand, stem):
                t += [w, fold(w)]
    if depth >= 2:
        t += dw.KEYWORDS[:40] if depth == 2 else dw.KEYWORDS
    return list(dict.fromkeys(x for x in t if x))


def _idna(d):
    try:
        d = d.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    if not is_com_domain(d):
        return None
    first = d.split(".")[0]
    return (
        d
        if re.fullmatch(r"[a-z0-9-]{1,63}(\.[a-z0-9-]{1,63})+", d)
        and not first.startswith("-")
        and not first.endswith("-")
        else None
    )


def keyword_candidates(domain, keywords, depth=2):
    depth = max(1, min(3, int(depth)))
    domain = dw.normalize_domain(domain)
    brand_full, _ = dw.split_domain(domain)
    brand_full = brand_full.split(".")[-1]
    stem, num = split_brand_and_num(brand_full)
    prof = LOCKED_TARGETS.get(stem, {})
    if not num and prof.get("num_hint"):
        num = str(prof["num_hint"])
    roots = list(dict.fromkeys([x for x in (stem, brand_full) if x]))

    user_t = tokens(keywords, brand_full, 1)
    for kw in keywords:
        parts = [re.sub(r"[^\w]", "", w) for w in re.split(r"[\s,;/|]+", kw.lower())]
        parts = [p for p in parts if len(p) >= 2 and fold(p) not in roots]
        if len(parts) >= 2:
            user_t += ["".join(parts), "-".join(parts), fold("".join(parts)), fold("-".join(parts))]
    user_t = list(dict.fromkeys(user_t))
    builtin = [t for t in tokens([], brand_full, depth) if t not in user_t]
    tl, short, out = ["com"], ["com"], {}
    pats = lambda b, t: (b + t, t + b, f"{b}-{t}", f"{t}-{b}")

    def add(lab, tlds, kind):
        for x in tlds:
            d = _idna(f"{lab}.{x}")
            if d and d != domain and is_com_domain(d):
                out.setdefault(d, kind)

    if num and stem:
        try:
            nv = int(num)
            back_span = 6 if prof else 4
            fwd_span = 22 if prof else 12
            for delta in range(-back_span, fwd_span + 1):
                if nv + delta > 0:
                    add(f"{stem}{nv + delta}", short, "num-band-clone")
                    add(f"{stem}-{nv + delta}", short, "num-band-clone")
        except ValueError:
            pass

    for r in roots:
        for t in user_t:
            for lab in pats(r, t):
                add(lab, tl, "custom-keyword")
        for t in builtin:
            for lab in pats(r, t):
                add(lab, tl if depth >= 3 else short, "keyword-combo")
        for n_s in ("1", "2", "3", "4", "5", "2026", "giris", "kayit", "guncel", "tr", "vip"):
            add(f"{r}{n_s}", short, "brand-variant")
            add(f"{r}-{n_s}", short, "brand-variant")

    if stem:
        for tr_root in truncated_root_variants(stem):
            add(tr_root, short, "typo-brand")
            add(f"{tr_root}giris", short, "typo-keyword")
            add(f"{tr_root}-giris", short, "typo-keyword")
            if num:
                add(f"{tr_root}{num}", short, "typo-brand")

    if depth >= 2 and stem:
        typos = [
            v
            for v, k in dw.label_variants(stem).items()
            if k in ("omission", "transposition", "homoglyph", "repetition")
        ][:140]
        for v in typos:
            add(v, short, "typo-brand")
            if num:
                add(f"{v}{num}", short, "typo-brand")
            for t in user_t[:12]:
                for lab in (v + t, f"{v}-{t}"):
                    add(lab, short, "typo-keyword")
    return dict(list(out.items())[:CAP[depth]])


_TWO = ("com", "net", "org", "gov", "edu", "co")


def ct_search(brand, toks, domain, depth=2):
    stem, _ = split_brand_and_num(brand)
    b = stem or brand
    qs = [b]
    if depth >= 2:
        qs += [f"{b}%{t}" for t in toks[:10]] + [f"{t}%{b}" for t in toks[:5]]
    out = set()
    for q in dict.fromkeys(qs):
        data = _get_json(f"https://crt.sh/?q={quote('%' + q + '%')}&output=json", timeout=25)
        if not isinstance(data, list):
            continue
        for row in data[:10000]:
            for n in str(row.get("name_value", "")).lower().split("\n"):
                p = n.strip().lstrip("*.").split(".")
                if len(p) < 2:
                    continue
                reg = ".".join(p[-(3 if len(p) >= 3 and p[-2] in _TWO else 2):])
                if b in reg and reg != domain and is_com_domain(reg):
                    out.add(reg)
    return out


def hits_to_candidates(hits, brand, own):
    out = {}
    for h in hits:
        start = (h.get("domain") or "").removeprefix("www.")
        final = (h.get("final_domain") or "").removeprefix("www.")
        src = str(h.get("source", ""))
        is_ad = src.endswith("-reklam")
        is_bio = src == "telegram-bio-link"
        kind = "social-bio-link" if is_bio else ("ad-redirect" if is_ad else "search-hit")
        for dom_cand in (start, final):
            if dom_cand and is_com_domain(dom_cand) and not in_own(dom_cand, own):
                out.setdefault(dom_cand, kind)
                lbl, _ = dw.split_domain(dom_cand)
                for sfx in ("1", "2", "3", "giris", "kayit", "guncel"):
                    d_var = _idna(f"{lbl}{sfx}.com")
                    if d_var and not in_own(d_var, own):
                        out.setdefault(d_var, "redirect-variant")
    clean = {}
    for d, k in out.items():
        try:
            nd = dw.normalize_domain(d)
            if is_com_domain(nd):
                clean[nd] = k
        except ValueError:
            pass
    return dict(list(clean.items())[:900])
