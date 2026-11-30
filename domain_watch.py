#!/usr/bin/env python3
import ipaddress
import re
import socket
import ssl
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

HOMOGLYPHS = {
    "a": ["à", "á", "â", "ä", "ã", "å", "4"],
    "b": ["d", "lb", "6"],
    "c": ["e", "ç"],
    "d": ["b", "cl", "dl"],
    "e": ["c", "é", "è", "ê", "ë", "3"],
    "g": ["q", "9", "ğ"],
    "h": ["lh", "ih"],
    "i": ["1", "l", "ı", "í", "ì", "ï"],
    "l": ["1", "i", "I"],
    "m": ["rn", "nn"],
    "n": ["m", "r"],
    "o": ["0", "ö", "ó", "ò", "ô", "ø"],
    "s": ["5", "ş", "z"],
    "u": ["ü", "ú", "ù", "û", "v"],
    "v": ["u", "w"],
    "w": ["vv", "v"],
    "y": ["j", "ý"],
    "z": ["s", "2"],
}

KEYBOARD_NEIGHBORS = {
    "q": "wa", "w": "qes", "e": "wrd", "r": "etf", "t": "ryg", "y": "tuh",
    "u": "yij", "i": "uok", "o": "ipl", "p": "o",
    "a": "qsz", "s": "awdx", "d": "sefc", "f": "drgv", "g": "fthb",
    "h": "gyjn", "j": "huk", "k": "jil", "l": "ko",
    "z": "asx", "x": "zsc", "c": "xdv", "v": "cfb", "b": "vgn",
    "n": "bhm", "m": "nj",
}

KEYWORDS = [
    "login", "giris", "giriş", "online", "secure", "guvenli", "destek",
    "support", "official", "resmi", "shop", "store", "magaza", "mobil",
    "mobile", "app", "web", "my", "benim", "hesap", "account", "odeme",
    "payment", "kampanya", "indirim", "bonus", "yardim", "help", "tr",
]

COMMON_TLDS = [
    "com", "net", "org", "co", "info", "xyz", "online", "site",
    "shop", "store", "top", "app", "io", "com.tr", "net.tr", "tr",
]

_PARKED_RX = re.compile(
    r"domain (?:is )?for sale|buy this domain|satılık domain|parked|sedoparking|this domain may be|hugedomains|dan\.com|afternic|website\.ws|your internet address for life",
    re.I,
)


def normalize_domain(value):
    raw = str(value or "").strip()
    if not raw or len(raw) > 2048:
        raise ValueError("Domain boş veya çok uzun.")
    parsed = urlparse(raw if "://" in raw else "//" + raw)
    if parsed.username or parsed.password or parsed.port not in (None, 80, 443):
        raise ValueError("Kullanıcı bilgisi veya özel port kabul edilmiyor.")
    host = (parsed.hostname or "").rstrip(".").lower()
    if not host or "/" in host or "\\" in host:
        raise ValueError("Geçerli bir domain girin.")
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError as exc:
        raise ValueError("Domain IDN biçimine dönüştürülemedi.") from exc
    host = host.removeprefix("www.")
    if len(host) > 253 or "." not in host:
        raise ValueError("Geçerli bir tam domain girin.")
    labels = host.split(".")
    if any(not label or len(label) > 63 or not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?", label) for label in labels):
        raise ValueError("Domain biçimi geçersiz.")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return host
    raise ValueError("IP adresi değil, domain adı girin.")


def split_domain(domain):
    domain = domain.lower().strip().removeprefix("www.")
    parts = domain.split(".")
    if len(parts) >= 3 and parts[-2] in ("com", "net", "org", "gov", "edu", "co"):
        return ".".join(parts[:-2]), ".".join(parts[-2:])
    return ".".join(parts[:-1]), parts[-1]


def label_variants(label):
    out = {}

    def add(v, kind):
        if v and v != label and v not in out:
            out[v] = kind

    for i in range(len(label)):
        add(label[:i] + label[i + 1:], "omission")
    for i in range(len(label)):
        add(label[:i] + label[i] + label[i:], "repetition")
    for i in range(len(label) - 1):
        add(label[:i] + label[i + 1] + label[i] + label[i + 2:], "transposition")
    for i, ch in enumerate(label):
        for n in KEYBOARD_NEIGHBORS.get(ch, ""):
            add(label[:i] + n + label[i + 1:], "keyboard-replace")
            add(label[:i] + n + label[i:], "keyboard-insert")
    for i, ch in enumerate(label):
        for g in HOMOGLYPHS.get(ch, []):
            add(label[:i] + g + label[i + 1:], "homoglyph")
    for d in ["1", "2", "123", "2025", "2026"]:
        add(label + d, "digit-suffix")
    for kw in KEYWORDS:
        for sep in ("", "-"):
            add(label + sep + kw, "keyword-suffix")
            add(kw + sep + label, "keyword-prefix")
    return out


def generate_candidates(domain, extra_tlds=()):
    domain = normalize_domain(domain)
    label, tld = split_domain(domain)
    cands = {}

    def add(d, kind):
        try:
            d = d.encode("idna").decode("ascii")
        except UnicodeError:
            return
        if d != domain and d not in cands and 3 < len(d) <= 253:
            cands[d] = kind

    for v, kind in label_variants(label).items():
        add(f"{v}.{tld}", kind)
    for t in list(COMMON_TLDS) + list(extra_tlds):
        if t != tld:
            add(f"{label}.{t}", "tld-swap")
    return cands


def resolve(domain, timeout=4):
    try:
        domain = normalize_domain(domain)
        infos = socket.getaddrinfo(domain, 443, type=socket.SOCK_STREAM)
        return sorted({i[4][0].split("%")[0] for i in infos})
    except (socket.gaierror, socket.timeout, UnicodeError, OSError, ValueError):
        return []


UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
_verified_ctx = ssl.create_default_context()
_insecure_ctx = ssl.create_default_context()
_insecure_ctx.check_hostname = False
_insecure_ctx.verify_mode = ssl.CERT_NONE


def _public_host(host):
    try:
        ips = resolve(host)
        return bool(ips) and all(ipaddress.ip_address(ip).is_global for ip in ips)
    except (ValueError, OSError):
        return False


class _PublicRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlparse(newurl)
        if target.scheme not in ("http", "https") or not target.hostname:
            raise ValueError("Güvenli olmayan yönlendirme engellendi.")
        if target.username or target.password or target.port not in (None, 80, 443):
            raise ValueError("Güvenli olmayan yönlendirme hedefi engellendi.")
        if not _public_host(target.hostname):
            raise ValueError("Özel veya çözümlenemeyen IP'ye yönlendirme engellendi.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(domain, timeout=6, max_bytes=400_000):
    try:
        domain = normalize_domain(domain)
        if not _public_host(domain):
            return None
    except ValueError:
        return None

    for scheme in ("https", "http"):
        req = Request(
            f"{scheme}://{domain}/",
            headers={
                "User-Agent": UA,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
            },
        )
        contexts = ((_verified_ctx, True), (_insecure_ctx, False)) if scheme == "https" else ((None, None),)
        for ctx, verified in contexts:
            try:
                handlers = [_PublicRedirectHandler()]
                if ctx is not None:
                    handlers.append(HTTPSHandler(context=ctx))
                opener = build_opener(*handlers)
                try:
                    response = opener.open(req, timeout=timeout)
                except HTTPError as http_error:
                    response = http_error
                with response as r:
                    raw = r.read(max_bytes + 1)[:max_bytes]
                    charset = r.headers.get_content_charset() or "utf-8"
                    try:
                        html = raw.decode(charset, "replace")
                    except LookupError:
                        html = raw.decode("utf-8", "replace")
                    return {
                        "final_url": r.geturl(),
                        "status": r.code if hasattr(r, "code") else r.status,
                        "html": html,
                        "tls_verified": verified,
                    }
            except ssl.SSLError:
                if verified is True and scheme == "https":
                    continue
                break
            except Exception:
                break
    return None


def features(html_text):
    title = re.search(r"<title[^>]*>(.*?)</title>", html_text, re.I | re.S)
    clean_title = re.sub(r"\s+", " ", title.group(1)).strip() if title else ""
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", html_text, flags=re.I | re.S)
    text = re.sub(r"<[^>]+>", " ", text)
    plain = re.sub(r"\s+", " ", text).strip()
    words = re.findall(r"\w+", plain.lower())
    structure = re.findall(r"<([a-z0-9]+)|class=[\"']([^\"']+)", html_text.lower())
    struct_tokens = {a or b for a, b in structure}
    has_pass = bool(re.search(r"type=[\"']?password", html_text, re.I))
    has_card = bool(re.search(r"(card.?number|kart.?no|cvv|cvc|iban)", html_text, re.I))
    parked = bool(_PARKED_RX.search(clean_title + " " + plain[:1000])) and not has_pass and not has_card
    return {
        "title": clean_title,
        "words": words,
        "struct": struct_tokens,
        "has_password": has_pass,
        "has_card": has_card,
        "is_parked": parked,
        "links": set(re.findall(r"(?:src|href)=[\"']([^\"']+\.(?:png|jpg|jpeg|svg|ico|css|js))", html_text, re.I)),
    }


def shingles(words, n=3):
    return {" ".join(words[i:i + n]) for i in range(max(0, len(words) - n + 1))}


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def similarity(orig, cand):
    text_sim = jaccard(shingles(orig["words"]), shingles(cand["words"]))
    struct_sim = jaccard(orig["struct"], cand["struct"])
    fn = lambda s: {x.split("/")[-1] for x in s}
    asset_sim = jaccard(fn(orig["links"]), fn(cand["links"]))
    return round(0.5 * text_sim + 0.3 * struct_sim + 0.2 * asset_sim, 3)


def analyze(domain, kind, original_domain, original_feat, brand, do_fetch=True):
    ips = resolve(domain)
    brand_l = (brand or "").lower()
    rec = {
        "domain": domain, "technique": kind, "resolves": bool(ips),
        "ips": ",".join(ips), "http_status": "", "final_url": "", "title": "",
        "similarity": 0.0, "has_password": False, "has_card": False, "is_parked": False,
        "mentions_brand": False, "redirects_to_original": False,
        "score": 0, "notes": "", "tls_verified": None,
    }
    if not ips:
        return rec
    score = 12

    if do_fetch:
        page = fetch(domain)
        if page:
            rec["http_status"] = page["status"]
            rec["tls_verified"] = page.get("tls_verified")
            rec["final_url"] = page["final_url"]
            host = (urlparse(page["final_url"]).hostname or "").removeprefix("www.")
            if host == original_domain.removeprefix("www."):
                rec["redirects_to_original"] = True
                rec["notes"] = "Orijinale yönleniyor"
                rec["score"] = 5
                return rec
            if host and host != domain:
                score += 18
                rec["notes"] = f"Farklı hedefe yönleniyor: {host}"
            f = features(page["html"])
            rec["title"] = f["title"][:120]
            rec["has_password"] = f["has_password"]
            rec["has_card"] = f["has_card"]
            rec["is_parked"] = f["is_parked"]
            rec["mentions_brand"] = bool(brand_l and brand_l in page["html"].lower())
            if original_feat:
                rec["similarity"] = similarity(original_feat, f)
                score += int(rec["similarity"] * 50)
                if f["title"] and f["title"] == original_feat["title"]:
                    score += 12
            if rec["mentions_brand"]:
                score += 14
            if rec["has_password"]:
                score += 18
            if rec["has_card"]:
                score += 18
            if rec["is_parked"]:
                score = min(15, max(5, score - 35))
                rec["notes"] = "Park / satış sayfası görünüyor"
        else:
            rec["notes"] = "DNS var ama web sitesi yanıt vermiyor"
    if kind in ("homoglyph", "keyword-suffix", "keyword-prefix", "digit-suffix", "omission", "repetition", "custom-keyword", "typo-keyword", "search-hit", "ad-redirect", "social-bio-link") and not rec["is_parked"]:
        score += 8
    rec["score"] = min(15, rec["score"]) if rec["is_parked"] else min(score, 100)
    return rec
