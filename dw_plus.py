"""AegisWatch eklentisi (dw_plus.py) - domain_watch_app.py ile aynı klasöre koyun."""
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import json
import os
import re
import socket as _s
import ssl
import threading
import time
from urllib.error import HTTPError
from urllib.parse import quote, quote_plus, urljoin, urlparse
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
    r"(giris|giriş|login|destek|support|resmi|official|kampanya|bonus|hesap|account|odeme|ödeme|indir|apk|whatsapp|canli|canlı|dogrula|doğrula|sponsor|reklam)",
    re.I,
)


def host_of(url):
    return (urlparse(url).hostname or "").lower().removeprefix("www.")


def in_own(host, own):
    return any(host == o or host.endswith("." + o) for o in own)


def trace(url, max_hops=8, timeout=6, allow_private=False):
    chain, seen, how = [], set(), "start"
    for _ in range(max_hops):
        p = urlparse(url)
        entry = {"url": url, "host": host_of(url), "how": how}
        chain.append(entry)
        if p.scheme not in ("http", "https") or not p.hostname:
            entry["how"] = "blocked"
            break
        if not allow_private and not dw._public_host(p.hostname):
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
            body = r.read(80_000).decode("utf-8", "replace")
        except HTTPError as e:
            loc = e.headers.get("Location")
            if 300 <= e.code < 400 and loc:
                nxt, how = urljoin(url, loc), f"http{e.code}"
            else:
                try:
                    body = e.read(80_000).decode("utf-8", "replace")
                except Exception:
                    pass
        except Exception:
            entry["how"] = "error"
            break
        if not nxt:
            m = _META.search(body)
            if m:
                nxt, how = urljoin(url, m.group(1)), "meta"
            else:
                for rx in _JS:
                    m = rx.search(body)
                    if m:
                        nxt, how = urljoin(url, m.group(1)), "js"
                        break
        if not nxt:
            break
        url = nxt
    return chain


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


def verify_hit(hit, own, brand=None):
    ch = trace(hit["url"])
    j = judge(ch, own)
    hit["chain"] = [f'{c["how"]}: {c["url"]}' for c in ch]
    hit["final_domain"] = j["final"]
    hit["final_url"] = ch[-1]["url"]
    b = (brand or "").lower()
    combined = f"{hit.get('title', '')} {hit.get('url', '')} {j['final']}".lower()
    brand_or_lure = bool((b and b in combined) or _LURE_RX.search(combined))
    src = str(hit.get("source", ""))
    is_ad = src.endswith("-reklam")
    is_social_bio = src == "telegram-bio-link"

    if j["start_trusted"] and not j["final_trusted"]:
        hit.update(
            status="danger",
            risk=95,
            label="GÜVENİLİR GÖRÜNÜP BAŞKA SİTEYE YÖNLENDİRİYOR",
            reason=f"{j['start']} adresi {j['hops']} adımda {j['final']} adresine gidiyor.",
        )
    elif not j["start_trusted"] and j["final_trusted"] and j["hops"]:
        hit.update(
            status="safe",
            risk=5,
            label="ORİJİNAL SİTEYE YÖNLENİYOR",
            reason=f"{j['start']} -> {j['final']} (resmi adres).",
        )
    elif is_social_bio and not j["final_trusted"]:
        hit.update(
            status="danger",
            risk=94,
            label="SAHTE SOSYAL MEDYA YÖNLENDİRME LİNKİ",
            reason=f"Sahte Telegram hesabından çıkan bağlantı '{j['final'] or j['start']}' adresine yönlendiriyor.",
        )
    elif is_ad and not j["final_trusted"]:
        hit.update(
            status="danger",
            risk=92,
            label="SAHTE / ŞÜPHELİ SPONSOR REKLAM YÖNLENDİRMESİ",
            reason=f"Sponsorlu/reklam sonucu '{j['start']}' üzerinden '{j['final']}' adresine yönleniyor.",
        )
    elif b and j["start"] != j["final"] and not j["final_trusted"] and b in j["final"]:
        hit.update(
            status="danger",
            risk=90,
            label="YÖNLENDİRME HEDEFİ MARKA TAKLİDİ",
            reason=f"{j['start']} bağlantısı {j['hops']} adımda marka taklidi görünen {j['final']} adresine gidiyor.",
        )
    elif j["start"] != j["final"] and not j["final_trusted"]:
        if brand_or_lure:
            hit["risk"] = max(hit.get("risk", 0), 78)
            hit["status"] = "danger"
            hit["label"] = "ŞÜPHELİ YÖNLENDİRME ZİNCİRİ"
            hit["reason"] += f" {j['start']} üzerinden {j['final']} adresine yönleniyor."
        else:
            hit["risk"] = max(hit.get("risk", 0), 42)
            hit["status"] = "warning"
            hit["label"] = "DIŞ HEDEF YÖNLENDİRMESİ"
            hit["reason"] += f" {j['start']} -> {j['final']} yönlendirmesi tespit edildi."
    if hit.get("listed") and not j["final_trusted"]:
        hit.update(
            status="danger",
            risk=max(hit.get("risk", 0), 92),
            label="TEHDİT AKIŞINDA LİSTELİ",
            reason=f"{hit.get('source')} oltalama listesinde yer alıyor ({j['final'] or j['start']}).",
        )
    return hit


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


def dns_sweep(domains, workers=48, retries=2, on_progress=None):
    uniq = list(dict.fromkeys(domains))
    todo, res, total = uniq, {}, len(uniq)
    for attempt in range(retries + 1):
        w, retry = max(8, workers // (attempt + 1)), []
        with ThreadPoolExecutor(w) as ex:
            for k in range(0, len(todo), 300):
                chunk = todo[k:k + 300]
                for d, (ips, temp) in zip(chunk, ex.map(_resolve2, chunk)):
                    if ips:
                        res[d] = ips
                    elif temp and attempt < retries:
                        retry.append(d)
                    else:
                        res.setdefault(d, [])
                if on_progress and attempt == 0:
                    on_progress(min(k + 300, len(todo)), total)
        todo = retry
        if not todo:
            break
        time.sleep(1.5)
    return res


def cluster(ipmap, min_size=3, parked_size=25):
    by = defaultdict(list)
    for d, ips in ipmap.items():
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
                r.setdefault("why", []).append(f"{ip} adresinde {len(ds)} domain var (park/toplu barındırma olabilir)")
            else:
                r["score"] = min(100, r["score"] + 12)
                r.setdefault("why", []).append(f"Aynı IP'de ({ip}) {len(ds)} benzer domain: " + ", ".join(sorted(ds)[:4]))
            r["why_text"] = "; ".join(r["why"])
            break


def is_parked(html):
    return bool(dw._PARKED_RX.search(html or ""))


TEMPLATES = [
    "{k}", "{k} giriş", "{k} resmi site", "{k} müşteri hizmetleri",
    "{k} kampanya", "{k} indir", "{k} telefon", "{k} indirim",
]
EXTRA_TEMPLATES = [
    "{k} güncel giriş", "{k} yeni adres", "{k} üye ol", "{k} şifre yenileme",
    "{k} apk indir", "{k} whatsapp hattı", "{k} resmi giriş sayfası", "{k} sponsorlu giriş",
]

_NEXT, _LOCK = {}, threading.Lock()
GAP = {"Brave": 1.1, "Serper/Google": 0.25, "SearXNG": 0.4, "Mojeek": 1.1, "fallback": 1.6}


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
                time.sleep(2.0)
    return None


def brave(q, n=20, page=0):
    key = os.environ.get("BRAVE_API_KEY", "").strip()
    if not key:
        return None
    d = _get_json(
        f"https://api.search.brave.com/res/v1/web/search?q={quote_plus(q)}&count={n}&offset={page}&country=tr&search_lang=tr",
        {"X-Subscription-Token": key, "Accept": "application/json"},
    )
    return [
        {"title": x.get("title", ""), "url": x["url"], "source": "brave"}
        for x in ((d or {}).get("web", {}).get("results") or [])
        if x.get("url")
    ]


def serper(q, n=20, page=0):
    key = os.environ.get("SERPER_API_KEY", "").strip()
    if not key:
        return None
    d = _get_json(
        "https://google.serper.dev/search",
        {"X-API-KEY": key, "Content-Type": "application/json"},
        json.dumps({"q": q, "gl": "tr", "hl": "tr", "num": n, "page": page + 1}).encode(),
    )
    out = [
        {"title": x.get("title", ""), "url": x.get("link", ""), "source": "serper"}
        for x in (d or {}).get("organic", [])
        if x.get("link")
    ]
    out += [
        {"title": x.get("title", ""), "url": x.get("link", ""), "source": "serper-reklam"}
        for x in (d or {}).get("ads", [])
        if x.get("link")
    ]
    return out


def searxng(q, n=20, page=0):
    base = os.environ.get("SEARXNG_URL", "").strip().rstrip("/")
    if not base:
        return None
    d = _get_json(f"{base}/search?q={quote_plus(q)}&format=json&language=tr-TR&pageno={page + 1}")
    return [
        {"title": x.get("title", ""), "url": x["url"], "source": "searxng"}
        for x in ((d or {}).get("results") or [])
        if x.get("url")
    ][:n]


def mojeek(q, n=20, page=0):
    key = os.environ.get("MOJEEK_API_KEY", "").strip()
    if not key or page:
        return None
    d = _get_json(f"https://www.mojeek.com/search?q={quote_plus(q)}&fmt=json&t={n}&api_key={quote_plus(key)}")
    return [
        {"title": x.get("title", ""), "url": x["url"], "source": "mojeek"}
        for x in (((d or {}).get("response") or {}).get("results") or [])
        if x.get("url")
    ]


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
    return names + ["Telegram/X Probe", "OpenPhish", "urlscan", "DDG/Yahoo (yedek)"]


def source_summary(hits):
    c = Counter(h.get("source", "web") for h in hits)
    return "Aktif: " + ", ".join(active_sources()) + " | Bulunan: " + (
        ", ".join(f"{k} {v}" for k, v in c.most_common()) or "yok"
    )


def build_targeted_queries(keywords, brand="", domain="", depth=2):
    brand_clean = (brand or "").strip().lower()
    dom_clean = (domain or "").strip().lower()
    base_terms = []
    for kw in keywords:
        k = re.sub(r"\s+", " ", str(kw or "").strip())
        if not k:
            continue
        base_terms.append(k)
        if brand_clean and brand_clean not in k.lower():
            base_terms.append(f"{brand_clean} {k}")
    if brand_clean and not base_terms:
        base_terms.append(brand_clean)

    tpl = TEMPLATES[:4] if depth == 1 else TEMPLATES if depth == 2 else TEMPLATES + EXTRA_TEMPLATES
    cap = {1: 18, 2: 56, 3: 110}[depth]
    queries = []
    for term in dict.fromkeys(base_terms):
        for t in tpl:
            q = t.format(k=term)
            if dom_clean and brand_clean and brand_clean in q.lower():
                q = f"{q} -site:{dom_clean}"
            queries.append(q)
    return list(dict.fromkeys(queries))[:cap]


def search_all(keywords, fallback, per_query=10, depth=2, brand="", domain=""):
    depth = max(1, min(3, int(depth)))
    pages = {1: 1, 2: 1, 3: 2}[depth]
    queries = build_targeted_queries(keywords, brand=brand, domain=domain, depth=depth)
    tasks = [(q, p) for q in queries for p in range(pages)]

    def one(task):
        q, p = task
        out = []
        for env, name, fn in PROVIDERS:
            if not os.environ.get(env, "").strip():
                continue
            _throttle(name, GAP.get(name, 0.5))
            try:
                out += fn(q, page=p) or []
            except Exception:
                pass
        if not out and p == 0:
            _throttle("fallback", GAP["fallback"])
            try:
                out = fallback(q, max_results=per_query) or []
            except Exception:
                out = []
        for h in out:
            h["keyword"] = q
        return out

    seen, hits = set(), []
    with ThreadPoolExecutor(4) as ex:
        for res in ex.map(one, tasks):
            for h in res or []:
                key = (host_of(h["url"]), urlparse(h["url"]).path)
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


def threat_feeds(brand, cap=60):
    out, brand = [], (brand or "").lower()
    if len(brand) >= 3:
        for u in _openphish():
            if brand in u.lower():
                out.append(
                    {
                        "title": "OpenPhish listesi",
                        "url": u,
                        "source": "openphish",
                        "keyword": "tehdit-akışı",
                        "listed": True,
                    }
                )
    key = os.environ.get("URLSCAN_API_KEY", "").strip()
    d = _get_json(
        "https://urlscan.io/api/v1/search/?q=" + quote_plus(f"page.domain:*{brand}*") + "&size=100",
        {"API-Key": key} if key else None,
    )
    seen = set()
    for x in (d or {}).get("results") or []:
        pg = x.get("page") or {}
        if pg.get("url") and pg.get("domain") not in seen:
            seen.add(pg.get("domain"))
            out.append(
                {
                    "title": pg.get("title") or pg.get("domain", ""),
                    "url": pg["url"],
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
            "client": {"clientId": "aegiswatch", "clientVersion": "1.5"},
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
                    reason="Google Safe Browsing bu adresi zararlı/oltalama olarak işaretlemiş.",
                )
            else:
                o["score"] = 100
                o.setdefault("why", []).append("Google Safe Browsing tarafından işaretlenmiş")
                o["why_text"] = "; ".join(o["why"])
    return len(bad)


_FOLD = str.maketrans("ıİşŞçÇğĞüÜöÖ", "iIsScCgGuUoO")


def fold(x):
    return x.translate(_FOLD).lower()


EXTRA_TLDS = [
    "cc", "vip", "club", "live", "life", "world", "link", "click", "icu", "cfd", "sbs", "bond", "lol",
    "pw", "ws", "me", "us", "eu", "biz", "cyou", "rest", "fun", "tech", "pro", "one", "digital",
    "support", "help", "cloud", "website", "space", "today", "services", "center", "company", "group", "bet", "win",
]
CAP = {1: 800, 2: 3500, 3: 8000}


def tld_list(depth, own_tld):
    t = (
        ["com", "net", "org"]
        if depth <= 1
        else list(dw.COMMON_TLDS) + EXTRA_TLDS[:12]
        if depth == 2
        else list(dw.COMMON_TLDS) + EXTRA_TLDS
    )
    return list(dict.fromkeys(t + [own_tld]))


def tokens(keywords, brand, depth=1):
    t = []
    for kw in keywords:
        for w in re.split(r"[\s,;/|]+", kw.lower()):
            w = re.sub(r"[^\w-]", "", w).strip("-")
            if len(w) >= 2 and fold(w) != brand:
                t += [w, fold(w)]
    if depth >= 2:
        t += dw.KEYWORDS[:20] if depth == 2 else dw.KEYWORDS
    return list(dict.fromkeys(x for x in t if x))


def _idna(d):
    try:
        d = d.encode("idna").decode("ascii")
    except UnicodeError:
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
    brand, tld = dw.split_domain(domain)
    brand = brand.split(".")[-1]
    user_t = tokens(keywords, brand, 1)
    for kw in keywords:
        parts = [re.sub(r"[^\w]", "", w) for w in re.split(r"[\s,;/|]+", kw.lower())]
        parts = [p for p in parts if len(p) >= 2 and fold(p) != brand]
        if len(parts) >= 2:
            user_t += ["".join(parts), "-".join(parts), fold("".join(parts)), fold("-".join(parts))]
    user_t = list(dict.fromkeys(user_t))
    builtin = [t for t in tokens([], brand, depth) if t not in user_t]
    tl, short, out = tld_list(depth, tld), list(dict.fromkeys([tld, "com", "net"])), {}
    pats = lambda b, t: (b + t, t + b, f"{b}-{t}", f"{t}-{b}")

    def add(lab, tlds, kind):
        for x in tlds:
            d = _idna(f"{lab}.{x}")
            if d and d != domain:
                out.setdefault(d, kind)

    for t in user_t:
        for lab in pats(brand, t):
            add(lab, tl, "custom-keyword")
    for t in builtin:
        for lab in pats(brand, t):
            add(lab, tl if depth >= 3 else short, "keyword-combo")
    if depth >= 3:
        typos = [
            v
            for v, k in dw.label_variants(brand).items()
            if k in ("omission", "transposition", "homoglyph", "repetition")
        ][:60]
        for v in typos:
            for t in user_t[:8]:
                for lab in (v + t, f"{v}-{t}"):
                    add(lab, short, "typo-keyword")
    return dict(list(out.items())[:CAP[depth]])


_TWO = ("com", "net", "org", "gov", "edu", "co")


def ct_search(brand, toks, domain, depth=2):
    qs = [brand]
    if depth >= 2:
        qs += [f"{brand}%{t}" for t in toks[:6]] + [f"{t}%{brand}" for t in toks[:3]]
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
                if brand in reg and reg != domain:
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
        if start and not in_own(start, own) and (h.get("status") in ("danger", "warning") or h.get("listed") or is_ad or is_bio):
            out[start] = kind
        if final and final != start and not in_own(final, own) and (h.get("risk", 0) >= 40 or is_ad or is_bio):
            out[final] = kind
    clean = {}
    for d, k in out.items():
        try:
            clean[dw.normalize_domain(d)] = k
        except ValueError:
            pass
    return dict(list(clean.items())[:400])
