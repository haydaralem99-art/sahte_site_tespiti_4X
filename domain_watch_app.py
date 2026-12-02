#!/usr/bin/env python3
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
from datetime import datetime, timezone
from difflib import SequenceMatcher
import html as html_lib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import re
import threading
from urllib.parse import parse_qs, quote_plus, urlparse
from urllib.request import Request, urlopen
import uuid
import webbrowser

import domain_watch as dw
import dw_plus as dp
import llm_helper as ai
import social_watch as sw


def _reports_dir():
    for base in (Path(__file__).resolve().parent, Path.home()):
        d = base / "reports"
        try:
            d.mkdir(exist_ok=True)
            (d / ".w").write_text("1")
            return d
        except OSError:
            continue
    raise SystemExit("Yazılabilir bir klasör bulunamadı.")


REPORTS = _reports_dir()
REPORTED = REPORTS / "reported.json"
FAKE_SAMPLES_FILE = REPORTS / "fake_samples.json"
INTEL_HISTORY_FILE = REPORTS / "intel_history.json"
LOGO_FILE = Path(__file__).resolve().parent / "logo.svg"
OK_DOM = re.compile(r"(?=.{3,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")

KW, HITS = [], {}
DEADLINE = 20

M_LOGO_SVG = """<svg class="m-emblem" viewBox="0 0 120 96" width="54" height="44" role="img" aria-label="M Logosu">
  <defs>
    <linearGradient id="mLeftTop" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#ffe46b"/>
      <stop offset="55%" stop-color="#ffc812"/>
      <stop offset="100%" stop-color="#e89e00"/>
    </linearGradient>
    <linearGradient id="mLeftLeg" x1="0%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#ffcf24"/>
      <stop offset="100%" stop-color="#e59800"/>
    </linearGradient>
    <linearGradient id="mLeftFlap" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#ffe97d"/>
      <stop offset="100%" stop-color="#f2aa05"/>
    </linearGradient>
    <linearGradient id="mRightTop" x1="100%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#ffe46b"/>
      <stop offset="55%" stop-color="#ffc812"/>
      <stop offset="100%" stop-color="#e89e00"/>
    </linearGradient>
    <linearGradient id="mRightLeg" x1="100%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#ffd22e"/>
      <stop offset="100%" stop-color="#e29300"/>
    </linearGradient>
    <linearGradient id="mRightFlap" x1="100%" y1="0%" x2="0%" y2="100%">
      <stop offset="0%" stop-color="#ffe97d"/>
      <stop offset="100%" stop-color="#f0a604"/>
    </linearGradient>
  </defs>
  <polygon points="18,6 60,48 60,64 18,43" fill="url(#mLeftTop)"/>
  <polygon points="18,6 18,43 29,48 29,88 18,92" fill="url(#mLeftLeg)"/>
  <polygon points="29,48 47,57 29,88" fill="url(#mLeftFlap)"/>
  <polygon points="102,6 60,48 60,64 102,43" fill="url(#mRightTop)"/>
  <polygon points="102,6 102,43 91,48 91,88 102,92" fill="url(#mRightLeg)"/>
  <polygon points="91,48 73,57 91,88" fill="url(#mRightFlap)"/>
</svg>"""


def safe_fetch(domain, timeout=6, max_bytes=400_000):
    try:
        page = _original_fetch(domain, timeout=timeout, max_bytes=max_bytes)
        if page:
            low = page.get("html", "").lower()
            HITS[domain] = sum(1 for k in KW if k and k in low)
        return page
    except Exception:
        return None


_original_fetch = dw.fetch
dw.fetch = safe_fetch


def with_deadline(fn, sec, *a):
    box = {}
    t = threading.Thread(target=lambda: box.setdefault("r", fn(*a)), daemon=True)
    t.start()
    t.join(sec)
    return box.get("r")


def check(domain, kind, orig_host, orig_feat, brand, own, do_fetch):
    try:
        rec = with_deadline(dw.analyze, DEADLINE, domain, kind, orig_host, orig_feat, brand, do_fetch)
        if rec is None:
            return {"domain": domain, "resolves": False, "score": 0, "notes": "zaman aşımı"}
        host = urlparse(rec.get("final_url") or "").hostname or ""
        if rec.get("final_url") and any(host == o or host.endswith("." + o) for o in own):
            rec.update(redirects_to_original=True, score=5, notes="Orijinal siteye yönleniyor")
        return rec
    except Exception as e:
        return {"domain": domain, "resolves": False, "score": 0, "notes": f"hata: {e}"}


def to_idna(d):
    try:
        nd = d.encode("idna").decode("ascii")
        return nd if dp.is_com_domain(nd) else None
    except UnicodeError:
        return None


def valid_domain(value):
    try:
        normalized = dw.normalize_domain(value).removeprefix("www.")
        return normalized if OK_DOM.fullmatch(normalized) else None
    except (TypeError, ValueError):
        return None


def http_json(url, timeout=15):
    try:
        with urlopen(Request(url, headers={"User-Agent": dw.UA}), timeout=timeout) as r:
            return json.loads(r.read(5_000_000).decode("utf-8", "replace"))
    except Exception:
        return None


def http_text(url, timeout=10):
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
        "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.8,en;q=0.7",
    }
    with urlopen(Request(url, headers=headers), timeout=timeout) as r:
        raw = r.read(1_500_000)
        try:
            return raw.decode(r.headers.get_content_charset() or "utf-8", "replace")
        except LookupError:
            return raw.decode("utf-8", "replace")


def _clean_search_url(href):
    return dp._clean_url(href)


def search_google_api(keyword, num=12):
    api_key = os.environ.get("GOOGLE_API_KEY", "").strip()
    cx = os.environ.get("GOOGLE_CX", "").strip()
    if not api_key or not cx:
        return None
    url = f"https://www.googleapis.com/customsearch/v1?key={quote_plus(api_key)}&cx={quote_plus(cx)}&q={quote_plus(keyword)}&num={min(num, 10)}"
    data = http_json(url, timeout=12)
    if not data or "items" not in data:
        return []
    out = []
    for it in data["items"]:
        u = _clean_search_url(it.get("link", ""))
        if u:
            out.append({"title": it.get("title", ""), "url": u, "source": "google-api"})
    return out


def search_ddg_html(keyword, max_results=15):
    raw_html = http_text(f"https://html.duckduckgo.com/html/?q={quote_plus(keyword)}", timeout=10)
    out = []
    for m in re.finditer(r'<a[^>]*class="[^"]*result__a[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', raw_html, re.S):
        real = _clean_search_url(m.group(1))
        title = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html_lib.unescape(m.group(2)))).strip()
        if real:
            out.append({"title": title, "url": real, "source": "duckduckgo"})
        if len(out) >= max_results:
            break
    return out


def search_yahoo_html(keyword, max_results=15):
    return dp.yahoo_html(keyword, max_results=max_results)


def search_bing_html(keyword, max_results=15):
    return dp.bing_html(keyword, max_results=max_results)


def search_keyword_live(keyword, max_results=15):
    collected = []
    seen = set()
    for env, _, fn in dp.PROVIDERS:
        if os.environ.get(env, "").strip():
            try:
                for it in fn(keyword, n=max_results, page=0) or []:
                    u = _clean_search_url(it.get("url", ""))
                    if u and u not in seen:
                        seen.add(u)
                        collected.append({**it, "url": u})
            except Exception:
                pass
    g_res = search_google_api(keyword, num=max_results) or []
    for it in g_res:
        if it["url"] not in seen:
            seen.add(it["url"])
            collected.append(it)
    for fn in (search_bing_html, search_ddg_html, search_yahoo_html):
        try:
            for it in fn(keyword, max_results=max_results):
                if it["url"] not in seen:
                    seen.add(it["url"])
                    collected.append(it)
        except Exception:
            continue
    return collected[:max_results]


def classify_search_hit(item, brand, own_set, official_domain):
    clean_u = _clean_search_url(item.get("url", "")) or item.get("url", "")
    host = (urlparse(clean_u).hostname or "").lower().removeprefix("www.")
    reg_brand, _ = dw.split_domain(host) if host else ("", "")
    stem, _ = dp.split_brand_and_num(brand)
    b_cmp = (stem or brand or "").lower()
    reg_stem, _ = dp.split_brand_and_num(reg_brand)
    trusted = any(host == o or host.endswith("." + o) for o in own_set)
    sim = SequenceMatcher(None, b_cmp, (reg_stem or reg_brand).lower()).ratio()
    title_l = (item.get("title") or "").lower()
    url_l = clean_u.lower()
    brand_hit = bool(b_cmp and (b_cmp in host or b_cmp in title_l or b_cmp in url_l))
    lure_hit = bool(dp._LURE_RX.search(f"{title_l} {url_l}"))
    src = str(item.get("source", ""))
    is_ad = src.endswith("-reklam")
    is_social_bio = src == "telegram-bio-link"

    if trusted:
        status, risk, label = "safe", 0, "GÜVENİLİR SİTE"
        reason = f"Onaylı site: {host} ({clean_u})"
    elif is_social_bio:
        status, risk, label = "danger", 95, "SAHTE SOSYAL YÖNLENDİRME"
        reason = f"Sahte sosyal hesap linki: {host} -> {clean_u}"
    elif is_ad:
        status, risk, label = "danger", 92, "SAHTE SPONSOR REKLAM"
        reason = f"Sponsorlu reklam adresi: {host} ({clean_u})"
    elif (brand_hit or sim >= 0.65) and (lure_hit or (b_cmp and b_cmp in host) or sim >= 0.72):
        status, risk, label = "danger", 88, "TAKLİT / SAHTE BAHSETME"
        reason = f"Taklit/sahte bahsetme adresi: {host} ({clean_u})"
    elif brand_hit or sim >= 0.55 or lure_hit:
        status, risk, label = "warning", 54, "İNCELEME GEREKTİREN SİTE"
        reason = f"İncelenecek adres: {host} ({clean_u})"
    else:
        status, risk, label = "safe", 10, "MARKA DIŞI SİTE"
        reason = f"Adres: {host} ({clean_u})"

    return {
        "title": host or item.get("title") or clean_u,
        "page_title": item.get("title") or "",
        "url": clean_u,
        "final_url": clean_u,
        "domain": host,
        "final_domain": host,
        "source": src or "web",
        "status": status,
        "risk": risk,
        "label": label,
        "reason": reason,
    }


def ct_candidates(brand, domain):
    stem, _ = dp.split_brand_and_num(brand)
    b = stem or brand
    out = set()
    data = http_json(f"https://crt.sh/?q=%25{b}%25&output=json", 20)
    if not isinstance(data, list):
        return out
    for row in data[:10000]:
        for n in str(row.get("name_value", "")).lower().split("\n"):
            parts = n.strip().lstrip("*.").split(".")
            if len(parts) < 2:
                continue
            k = 3 if len(parts) >= 3 and parts[-2] in ("com", "net", "org", "gov", "edu", "co") else 2
            reg = ".".join(parts[-k:])
            if b in reg and reg != domain and dp.is_com_domain(reg):
                out.add(reg)
    return out


def rdap_age(domain):
    d = http_json(f"https://rdap.org/domain/{domain}", 8) or {}
    for ev in d.get("events", []):
        if ev.get("eventAction") == "registration":
            try:
                t = datetime.fromisoformat(ev["eventDate"].replace("Z", "+00:00"))
                return (datetime.now(timezone.utc) - t).days
            except Exception:
                return None
    return None


def enrich(r):
    why, s = [], r["score"]
    if r.get("redirects_to_original"):
        r["why"], r["why_text"] = ["Orijinale yönleniyor"], "Orijinale yönleniyor"
        r["intel_class"] = "Güvenilir / Marka Dışı"
        return
    age = rdap_age(r["domain"]) if r.get("_rdap") else None
    r["age_days"] = age
    if age is not None:
        if age < 30:
            s += 25
            why.append(f"{age} gün önce kayıtlanmış (çok yeni)")
        elif age < 180:
            s += 12
            why.append(f"{age} gün önce kayıtlanmış (yeni)")
        else:
            why.append(f"{age} gün önce kayıtlanmış")
    if r.get("technique") == "num-band-clone":
        s += 24
        why.append("Orijinal sitenin güncel sayısal kuşağına komşu klon domain")
    if r.get("technique") == "learned-fake":
        s += 22
        why.append("Kaydedilmiş sahte site/yönlendirme örneklerinden türetildi")
    if r.get("technique") == "redirect-variant":
        s += 20
        why.append("Aramada bulunan yönlendirme/hedef adresten türetilen benzer domain")
    if r.get("technique") == "brand-variant":
        s += 16
        why.append("Orijinal site adından türetilen sayısal/güncel varyasyon")
    if r.get("technique") == "ct-log":
        why.append("Marka adıyla sertifika alınmış")
    if r.get("technique") == "search-hit":
        s += 16
        why.append("Arama sonuçlarında / yönlendirmede çıktı")
    if r.get("technique") == "ad-redirect":
        s += 24
        why.append("Sponsorlu / reklam yönlendirmesinde tespit edildi")
    if r.get("technique") == "social-bio-link":
        s += 25
        why.append("Sahte Telegram / sosyal medya hesabının profil linkinde tespit edildi")
    if r.get("technique") in ("custom-keyword", "typo-keyword", "typo-brand"):
        why.append("Anahtar kelime veya orijinal domainden türetilmiş sahte aday")
    if r.get("tls_verified") is False:
        why.append("HTTPS sertifikası doğrulanamadı")
    if r.get("similarity", 0) >= 0.55:
        s += 18
        why.append(f"Sayfa içeriği orijinale %{int(r['similarity'] * 100)} benziyor (sahte kopya sinyali)")
    elif r.get("similarity", 0) >= 0.4:
        why.append(f"Sayfa içeriği orijinale %{int(r['similarity'] * 100)} benziyor")
    if r.get("has_password"):
        why.append("Şifre/giriş formu var")
    if r.get("has_card"):
        why.append("Kart/IBAN alanı var")
    if r.get("mentions_brand"):
        s += 10
        why.append("Sayfada marka adı geçiyor (sahte bahsetme)")
    if r.get("is_parked"):
        why.append("Park/satış sayfası görünüyor")
    h = HITS.get(r["domain"], 0)
    if h:
        s += min(15, 5 * h)
        why.append(f"Anahtar kelimelerden {h} tanesi sayfada geçiyor")
    if not r.get("http_status"):
        why.append("Sayfa yanıt vermiyor")
    final_sc = min(s, 100)
    r["score"], r["why"], r["why_text"] = final_sc, why, "; ".join(why)
    r["intel_class"] = (
        "Kanıtlanmış / Yüksek Riskli" if final_sc >= 60
        else ("İncelenmesi Gereken" if final_sc >= 25 else "Güvenilir / Marka Dışı")
    )


def safe_enrich(r):
    try:
        enrich(r)
    except Exception as e:
        r["why"], r["why_text"] = [f"kanıt toplanamadı: {e}"], ""


def abuse_contacts(domain):
    out = set()

    def walk(ents):
        for e in ents or []:
            if "abuse" in e.get("roles", []):
                for it in (e.get("vcardArray") or [None, []])[1]:
                    if it and it[0] == "email":
                        out.add(it[3])
            walk(e.get("entities"))

    walk((http_json(f"https://rdap.org/domain/{domain}", 8) or {}).get("entities"))
    return sorted(out)


def build_report(job, dom):
    rec = next((r for r in job.get("results", []) if r["domain"] == dom), {})
    orig = job.get("original", {}).get("domain", "")
    text = (
        f"Konu: Marka taklidi / oltalama / sahte yönlendirme bildirimi\n\n"
        f"Bildirilen adres: {dom}\n"
        f"Taklit edilen orijinal site: {orig}\n"
        f"Tespit tarihi: {datetime.now().strftime('%d.%m.%Y')}\n"
        f"IP adres(ler)i: {rec.get('ips', '-')}\n\nGözlemler:\n"
        + "".join(f"- {w}\n" for w in rec.get("why", []))
        + "\nBildirimi yapan: [Ad Soyad / Kurum]\nİletişim: [e-posta / telefon]\n"
    )
    m = json.loads(REPORTED.read_text()) if REPORTED.exists() else {}
    return {"draft": text, "abuse": abuse_contacts(dom), "reported": m.get(dom, "")}


JOBS = {}
SCAN_LOCK = threading.Lock()


def run_job(jid, url, keywords, fetch_pages, own_extra=(), depth=2, manual=(), official_tg="", official_x="", fake_samples_raw=()):
    job = JOBS[jid]
    if not SCAN_LOCK.acquire(blocking=False):
        job.update(status="error", error="Başka bir tarama sürüyor. Bitmesini bekleyin.")
        return
    try:
        domain = dw.normalize_domain(url).removeprefix("www.")
        brand, tld = dw.split_domain(domain)
        stem, _ = dp.split_brand_and_num(brand)
        if stem not in dp.locked_allowed_brands():
            job.update(
                status="error",
                error="Kilitli hedef kapsamı dışında bir adres girildi. Yalnızca tanımlı hedefler taranabilir.",
            )
            return

        prof = dp.get_priority_profile(stem)
        own = {domain} | set(own_extra) | set(prof.get("known_domains", ()))

        auto_kws = dp.auto_keywords_from_target(url, brand=brand, depth=depth)
        merged_kws = list(dict.fromkeys(list(keywords or ()) + auto_kws))

        samples_all, samples_added = dp.save_fake_samples(FAKE_SAMPLES_FILE, fake_samples_raw, own_domains=own)
        saved_doms = {
            str(item.get(k) or "").lower().removeprefix("www.")
            for item in samples_all
            for k in ("domain", "final_domain")
            if item.get(k)
        }
        extra_q = dp.learned_queries(samples_all, brand=stem, depth=depth)
        ai_provider_used = ""
        if ai.active_ai_providers():
            job.update(stage="Yapay zeka ile niş arama sorguları üretiliyor")
            ai_qs, ai_provider_used = ai.generate_niche_queries(
                brand=stem,
                domain=domain,
                num_hint=str(prof.get("num_hint", "")),
                sample_domains=sorted(saved_doms),
                depth=depth,
            )
            if ai_qs:
                extra_q = list(dict.fromkeys(list(extra_q) + ai_qs))

        KW[:] = sorted({w for k in merged_kws for w in k.lower().split() if len(w) >= 3} | {k.lower() for k in merged_kws})
        HITS.clear()
        job.update(stage="Kilitli orijinal site ve köprü adresleri inceleniyor")
        fetch_target = prof.get("official_url") or (url if "://" in url else domain)
        page = dw.fetch(fetch_target)
        orig_feat = dw.features(page["html"]) if page else None
        if page and page.get("html"):
            orig_feat["text"] = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_lib.unescape(page["html"]))).strip()
        orig_host = (urlparse(page["final_url"]).hostname or domain).removeprefix("www.") if page else domain
        own.add(orig_host)

        job.update(stage="Telegram, X (Twitter) ve reklam kanallarında taklit hesaplar taranıyor")
        social_res = sw.scan_social_and_ads(
            brand=stem,
            keywords=merged_kws[:20],
            search_fn=search_keyword_live,
            official_tg_raw=official_tg,
            official_x_raw=official_x,
            own_domains=own,
            depth=depth,
        )
        social_accounts = social_res["social_accounts"]

        search_hits = []
        job.update(stage="Kilitli hedef için sahte kopyalar, yönlendirmeler ve bahsetmeler taranıyor")

        def _v(h):
            c = classify_search_hit(h, stem, own, domain)
            c["keyword"] = h.get("keyword", "")
            c["listed"] = h.get("listed", False)
            try:
                return dp.verify_hit(c, own, stem, saved_domains=saved_doms, orig_feat=orig_feat)
            except Exception:
                return c

        hits = dp.search_all(
            merged_kws,
            search_keyword_live,
            per_query={1: 10, 2: 15, 3: 20}[depth],
            depth=depth,
            brand=stem,
            domain=domain,
            extra_queries=extra_q,
        )
        for b_url in prof.get("bridge_urls", ()):
            cb = _clean_search_url(b_url)
            if cb:
                hits.append({"title": cb, "url": cb, "source": "bridge-probe", "keyword": "köprü-yönlendirme"})

        seen_urls = {h["url"] for h in hits}
        for eh in social_res["extra_web_hits"]:
            u = _clean_search_url(eh.get("url", ""))
            if u and u not in seen_urls and not sw.extract_social_info(u):
                seen_urls.add(u)
                hits.append({**eh, "url": u})

        job.update(stage="Tehdit akışları (OpenPhish, urlscan) taranıyor")
        hits += [f for f in dp.threat_feeds(stem) if f["url"] not in seen_urls]
        with ThreadPoolExecutor(max_workers=10) as ex:
            search_hits = [
                x for x in ex.map(_v, hits)
                if dp.is_com_domain(x.get("final_domain") or x.get("domain"))
            ]
        search_hits.sort(key=lambda x: -x["risk"])

        if manual:
            job.update(stage="Tarayıcıdan eklenen linkler ve yönlendirmeler inceleniyor")
            known = {h["url"] for h in search_hits}

            def _vm(u):
                clean_u = _clean_search_url(u) or (u if "://" in u else "http://" + u)
                s_info = sw.extract_social_info(clean_u)
                if s_info:
                    sc = sw.classify_social_hit(
                        {"title": s_info["canonical_url"], "url": clean_u, "source": "tarayici", "keyword": "elle"},
                        stem,
                        set(social_res["official_tg"]),
                        set(social_res["official_x"]),
                        own,
                    )
                    if sc:
                        social_accounts.append(sc)
                c = classify_search_hit({"title": clean_u, "url": clean_u, "source": "tarayici"}, stem, own, domain)
                c["keyword"] = "elle"
                try:
                    return dp.verify_hit(c, own, stem, saved_domains=saved_doms, orig_feat=orig_feat)
                except Exception:
                    return c

            with ThreadPoolExecutor(max_workers=10) as ex:
                extra_m = [
                    x for x in ex.map(_vm, [u for u in manual if u not in known])
                    if dp.is_com_domain(x.get("final_domain") or x.get("domain"))
                ]
                search_hits += extra_m
            search_hits.sort(key=lambda x: -x["risk"])
            social_accounts.sort(key=lambda x: (-x["risk"], x["platform"], x["handle"]))

        hit_cands = dp.hits_to_candidates(search_hits, stem, own)
        cands = {d: k for d, k in dw.generate_candidates(domain, extra_tlds=["com"]).items() if dp.is_com_domain(d)}
        for d, k in dp.learned_candidates(samples_all, brand=stem, own_domains=own, depth=depth).items():
            cands.setdefault(d, k)
        for d, k in dp.keyword_candidates(domain, merged_kws, depth).items():
            if dp.is_com_domain(d):
                cands.setdefault(d, k)
        for d, k in hit_cands.items():
            if dp.is_com_domain(d):
                cands.setdefault(d, k)
        for kw in merged_kws:
            k1, k2 = kw.replace(" ", ""), kw.replace(" ", "-")
            vs = {k1, k2} if stem in k1 else {stem + k1, k1 + stem, f"{stem}-{k2}", f"{k2}-{stem}"}
            for v in vs:
                d = to_idna(f"{v}.com")
                if d and d != domain and d not in cands:
                    cands[d] = "custom-keyword"

        job.update(stage="Sertifika kayıtları (crt.sh) taranıyor")
        ct = {d for d in (set(ct_candidates(stem, domain)) | dp.ct_search(stem, dp.tokens(merged_kws, stem, 1), domain, depth)) if dp.is_com_domain(d)}
        for d in sorted(ct)[: {1: 600, 2: 1800, 3: 4000}[depth]]:
            cands.setdefault(d, "ct-log")

        seen_path = REPORTS / f"{stem}_seen.json"
        seen = set(json.loads(seen_path.read_text())) if seen_path.exists() else set()
        for o in own:
            cands.pop(o, None)

        n_cands = len(cands)
        job.update(stage="DNS ön eleme yapılıyor", total=n_cands, done=0)
        ipmap = dp.dns_sweep(cands, on_progress=lambda d, t: job.update(done=d, total=t))
        clusters = dp.cluster(ipmap)
        cands = {d: k for d, k in cands.items() if ipmap.get(d) and dp.is_com_domain(d)}
        stats = {
            "candidates": n_cands,
            "dns_live": len(cands),
            "depth": depth,
            "saved_samples": len(samples_all),
            "added_samples": samples_added,
            "auto_keywords": len(auto_kws),
        }

        job.update(stage="Sahte kopyalar ve yönlendirme adayları taranıyor", total=len(cands), done=0)
        results = []
        with ThreadPoolExecutor(max_workers=40) as ex:
            futs = [ex.submit(check, d, k, orig_host, orig_feat, stem, own, fetch_pages) for d, k in cands.items()]
            for f in as_completed(futs):
                rec = f.result()
                if dp.is_com_domain(rec.get("domain")):
                    results.append(rec)
                job["done"] += 1

        live = [r for r in results if r.get("resolves") and dp.is_com_domain(r.get("domain"))]
        for r in live:
            r["new"] = r["domain"] not in seen
        top = sorted(live, key=lambda r: -r["score"])[:100]
        for r in top:
            r["_rdap"] = r["score"] >= 25
        job.update(stage="Kayıt tarihi, yönlendirme geçmişi ve kopya kanıtları inceleniyor")
        with ThreadPoolExecutor(max_workers=12) as ex:
            list(ex.map(safe_enrich, live))
        dp.apply_cluster_signals(live, clusters)
        dp.apply_safe_browsing(search_hits, live)
        if ai.active_ai_providers():
            job.update(stage="Yapay zeka ile bulgular ve sahte kopya/yönlendirme kanıtları değerlendiriliyor")
            rev_prov = ai.review_threats_with_ai(stem, domain, search_hits, live)
            if rev_prov:
                ai_provider_used = rev_prov
        dp.record_and_diff_history(INTEL_HISTORY_FILE, search_hits + live)
        search_hits.sort(key=lambda x: -x["risk"])
        live.sort(key=lambda r: -r["score"])
        seen_path.write_text(json.dumps(sorted(seen | {r["domain"] for r in live})))

        google_enabled = bool(os.environ.get("GOOGLE_API_KEY") and os.environ.get("GOOGLE_CX"))
        ai_label = ai_provider_used or (", ".join(ai.active_ai_providers()) if ai.active_ai_providers() else "Kapalı")
        job.update(
            status="done",
            stage="Tamamlandı",
            results=live,
            search_hits=search_hits,
            social_accounts=social_accounts,
            official_social={"telegram": social_res["official_tg"], "twitter": social_res["official_x"]},
            google_api_active=google_enabled,
            ai_active=ai_label,
            search_engine=dp.source_summary(search_hits) + f" | YZ: {ai_label}",
            stats=stats,
            original={"domain": domain, "title": orig_feat["title"] if orig_feat else ""},
        )
    except Exception as e:
        job.update(status="error", error=str(e))
    finally:
        SCAN_LOCK.release()


CSV_FIELDS = [
    "new", "score", "domain", "intel_class", "history_status", "technique", "similarity",
    "has_password", "has_card", "is_parked", "mentions_brand", "http_status", "tls_verified",
    "title", "ips", "final_url", "age_days", "why_text", "notes",
]

PAGE_TEMPLATE = r"""<!doctype html><html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<link rel="icon" type="image/svg+xml" href="/logo.svg">
<title>AegisWatch v2.3 — Kilitli Hedef &amp; Kuşak Geçiş İstihbaratı</title>
<style>
:root{--bg:#080b0f;--panel:#0e131b;--panel-2:#151c28;--line:rgba(226,232,240,.11);--line-gold:rgba(212,175,106,.34);
--ink:#f2f5fa;--mute:#9aa7ba;--gold:#d4af6a;--gold-soft:rgba(212,175,106,.13);--red:#ef6a57;--red-bg:rgba(239,106,87,.16);
--amber:#eab24a;--amber-bg:rgba(234,178,74,.16);--green:#3fc287;--green-bg:rgba(63,194,135,.16);--grey:#7a869a;--blue:#5aa9ff;--blue-bg:rgba(90,169,255,.15)}
*{box-sizing:border-box}
html{font-size:17px}
body{margin:0;background:radial-gradient(1000px 520px at 50% -12%,rgba(212,175,106,.11),transparent 62%),var(--bg);color:var(--ink);font:1rem/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,sans-serif;-webkit-font-smoothing:antialiased}
main{max-width:1240px;margin:0 auto;padding:42px 28px 100px}
.top{display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:28px;padding-bottom:22px;border-bottom:1px solid var(--line);flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:18px}
.brand-logo-wrap{display:flex;align-items:center;justify-content:center;flex:none;padding:2px 4px}
.m-emblem{width:62px;height:50px;display:block;filter:drop-shadow(0 6px 18px rgba(255,200,18,.22))}
h1{font:700 2rem/1.2 -apple-system,BlinkMacSystemFont,"Segoe UI",Inter,sans-serif;margin:0;letter-spacing:-.01em}
.sub{color:var(--mute);font-size:1rem;margin:6px 0 0;max-width:880px}
.pill{font-size:.85rem;color:var(--gold);background:var(--gold-soft);border:1px solid var(--line-gold);padding:7px 16px;border-radius:999px;font-weight:600}
form{background:linear-gradient(180deg,var(--panel),#0b1017);border:1px solid var(--line);border-radius:18px;padding:30px;display:grid;gap:22px;box-shadow:0 20px 60px rgba(0,0,0,.35)}
.grid2{display:grid;grid-template-columns:1fr 1fr;gap:22px}
@media(max-width:820px){.grid2{grid-template-columns:1fr}main{padding:26px 16px 80px}h1{font-size:1.5rem}}
label{font-size:.95rem;font-weight:600;color:#e3e9f3;display:block;margin-bottom:8px}
.hint{color:var(--mute);font-size:.85rem;margin-top:7px}
.autoprev{color:var(--gold);font-size:.84rem;margin-top:6px;background:var(--gold-soft);border:1px solid var(--line-gold);border-radius:9px;padding:8px 12px}
input[type=text]{width:100%;font:inherit;font-size:1.05rem;min-height:54px;padding:13px 16px;border-radius:12px;border:1px solid var(--line);background:var(--bg);color:var(--ink)}
input[type=text]::placeholder{color:#5c6a7d}
input:focus,button:focus,select:focus,textarea:focus{outline:none;border-color:var(--gold);box-shadow:0 0 0 3px rgba(212,175,106,.22)}
.foot{display:flex;align-items:center;justify-content:space-between;gap:16px;flex-wrap:wrap;padding-top:4px}
.chk{display:inline-flex;align-items:center;gap:11px;color:var(--mute);font-size:.95rem;cursor:pointer;margin:0;font-weight:400}
.chk input{accent-color:var(--gold);cursor:pointer;width:20px;height:20px}
button{font:inherit;font-size:.98rem;font-weight:600;padding:12px 22px;border-radius:11px;border:1px solid var(--gold);background:var(--gold);color:#0b0e13;cursor:pointer;transition:transform .12s,filter .12s}
button:hover{filter:brightness(1.08);transform:translateY(-1px)}
#go{font-size:1.1rem;padding:16px 42px;box-shadow:0 8px 28px rgba(212,175,106,.25)}
button.ghost{background:var(--panel-2);color:var(--ink);border-color:var(--line)}
button.ghost:hover{border-color:var(--line-gold);color:var(--gold)}
button:disabled{opacity:.45;cursor:wait;transform:none}
#msg{color:var(--red);font-size:1rem;min-height:1.4em;margin:14px 2px 0}
#prog{margin-top:22px;background:var(--panel);border:1px solid var(--line-gold);border-radius:14px;padding:20px 24px}
.pmeta{display:flex;justify-content:space-between;gap:12px;font-size:1.05rem;font-weight:600}
#bar{height:10px;background:rgba(255,255,255,.07);border-radius:999px;overflow:hidden;margin-top:14px}
#bar i{display:block;height:100%;width:0;background:linear-gradient(90deg,var(--gold),#f0d9a0);transition:width .35s}
#out{margin-top:36px}
.meta-bar{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px 20px;font-size:.92rem;color:var(--mute)}
.meta-bar strong{color:var(--ink)}
.modstrip{display:flex;gap:10px;flex-wrap:wrap;margin-top:14px}
.modchip{font-size:.82rem;padding:5px 12px;border-radius:999px;background:var(--panel-2);border:1px solid var(--line-gold);color:var(--gold)}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:16px;margin:22px 0 8px}
.stat{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px 22px;display:flex;flex-direction:column;gap:4px}
.stat b{font-size:2.4rem;line-height:1;font-weight:700;font-variant-numeric:tabular-nums}
.stat span{color:var(--mute);font-size:.93rem}
.stat.danger{border-color:rgba(239,106,87,.4);background:linear-gradient(180deg,var(--red-bg),var(--panel))}.stat.danger b{color:var(--red)}
.stat.warning{border-color:rgba(234,178,74,.35)}.stat.warning b{color:var(--amber)}
.stat.safe b{color:var(--green)}
h2{font-size:1.35rem;font-weight:700;margin:34px 0 14px}
.sechead{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap;margin-top:34px}
.sechead h2{margin:0}
.tools{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:14px 0}
select{font:inherit;font-size:.98rem;padding:11px 14px;border-radius:10px;border:1px solid var(--line);background:var(--panel);color:var(--ink)}
.cards{display:grid;gap:16px;margin-top:14px}
.card{background:var(--panel);border:1px solid var(--line);border-left:6px solid var(--grey);border-radius:14px;padding:20px 24px}
.card.danger{border-left-color:var(--red);background:linear-gradient(90deg,rgba(239,106,87,.07),var(--panel) 40%)}
.card.warning{border-left-color:var(--amber)}.card.safe{border-left-color:var(--green)}
.ch{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:10px}
.src{color:var(--mute);font-size:.82rem;border:1px solid var(--line);border-radius:6px;padding:2px 9px}
.icls{color:var(--gold);font-size:.8rem;background:var(--gold-soft);border:1px solid var(--line-gold);border-radius:6px;padding:2px 9px;font-weight:600}
.plat{font-size:.8rem;font-weight:700;border-radius:6px;padding:2px 10px;background:var(--blue-bg);color:var(--blue);border:1px solid rgba(90,169,255,.35)}
.risk{margin-left:auto;font-weight:700;font-size:.95rem;color:var(--mute)}
.card h3{margin:0 0 4px;font-size:1.15rem;font-weight:600;word-break:break-all}
.why{margin:10px 0 0;font-size:1rem;color:#d9e1ee}
.evlist{margin:10px 0 0;padding-left:18px;color:var(--mute);font-size:.9rem}
.chain{list-style:none;margin:14px 0 0;padding:12px 16px;display:grid;gap:8px;background:var(--bg);border:1px solid var(--line);border-radius:10px}
.chain li{display:flex;gap:12px;align-items:baseline;font:.86rem ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;word-break:break-all}
.how{flex:none;background:var(--panel-2);border:1px solid var(--line-gold);border-radius:6px;padding:1px 9px;color:var(--gold);font-size:.74rem}
.wrap{overflow-x:auto;background:var(--panel);border:1px solid var(--line);border-radius:14px}
table{border-collapse:collapse;width:100%;min-width:900px;font-size:.95rem}
th,td{text-align:left;padding:16px 18px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:.8rem;text-transform:uppercase;letter-spacing:.06em;color:var(--mute);font-weight:600;background:rgba(255,255,255,.02)}
tr:last-child td{border-bottom:0}
tbody tr:hover{background:rgba(255,255,255,.025)}
.dom{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:.92rem;color:#e9eff9;word-break:break-all;user-select:all}
.rk{display:inline-flex;align-items:center;justify-content:center;width:52px;height:52px;border-radius:50%;border:3px solid var(--c);color:var(--c);font-weight:700;font-size:1.05rem}
.new{background:var(--gold-soft);color:var(--gold);border:1px solid var(--line-gold);border-radius:6px;font-size:.72rem;padding:2px 8px;margin-left:8px;font-family:system-ui}
.tag{display:inline-block;border-radius:8px;font-size:.82rem;font-weight:700;padding:5px 12px;letter-spacing:.01em}
.tag.danger{background:var(--red-bg);color:var(--red)}.tag.warning{background:var(--amber-bg);color:var(--amber)}.tag.safe{background:var(--green-bg);color:var(--green)}
.t{color:var(--mute);font-size:.9rem}
#rp{margin-top:28px;background:var(--panel);border:1px solid var(--line-gold);border-radius:16px;padding:26px}
textarea{width:100%;font:.95rem/1.55 ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;padding:14px;border-radius:12px;border:1px solid var(--line);background:var(--bg);color:var(--ink)}
a{color:var(--gold);text-decoration:none}a:hover{text-decoration:underline}
details{background:var(--bg);border:1px solid var(--line);border-radius:12px;padding:14px 18px}
summary{cursor:pointer;font-weight:600;color:var(--gold)}
.qrow{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin:8px 0}
.qa{border:1px solid var(--line-gold);border-radius:8px;padding:6px 14px;font-size:.9rem;background:var(--panel-2)}
.note-foot{margin-top:22px;color:var(--mute);font-size:.88rem}
</style></head><body><main>
 <div class="top">
  <div class="brand">
   <div class="brand-logo-wrap">
    __M_LOGO_SVG__
   </div>
   <div>
    <h1>Kilitli Hedef &amp; Kuşak Geçiş İstihbaratı</h1>
    <p class="sub">Yalnızca tanımlı hedefler (maltcasino, dumanbet, sekabet, pinbahis, asyabahis, olabahis) için geniş sayısal kuşak, yönlendirme, sahte kopya ve bahsetme analizi yürütülür.</p>
   </div>
  </div>
  <span class="pill">AegisWatch · v2.3-locked</span>
 </div>

 <form id="f">
  <div class="grid2">
   <div>
    <label for="url">Orijinal sitenin güncel adresi</label>
    <input id="url" type="text" placeholder="site.com" autocomplete="off">
    <div class="hint">Tanımlı platform adreslerinden birini girin; kuşak ve kök otomatik kilitlenir.</div>
   </div>
   <div>
    <label for="own">Güncel / güvenilir domainler</label>
    <input id="own" type="text" placeholder="site1.com, site2.com" autocomplete="off">
    <div class="hint">Virgülle ayırın; size ait adresler riskten düşülür.</div>
   </div>
  </div>

  <div class="grid2">
   <div>
    <label for="tg">Orijinal Telegram adresi / kullanıcı adı</label>
    <input id="tg" type="text" placeholder="https://t.me/orijinalkanal veya @orijinalkanal" autocomplete="off">
    <div class="hint">Resmi Telegram kanal/hesaplarınızı girin; diğer benzer Telegram hesapları sahte olarak işaretlenir.</div>
   </div>
   <div>
    <label for="tw">Orijinal X (Twitter) hesabı</label>
    <input id="tw" type="text" placeholder="https://x.com/orijinalhesap veya @orijinalhesap" autocomplete="off">
    <div class="hint">Resmi X (Twitter) hesaplarınızı girin; diğer taklit hesaplar sahte olarak saptanır.</div>
   </div>
  </div>

  <div>
   <label for="kw">Ekstra anahtar kelimeler (isteğe bağlı — boş bırakabilirsiniz)</label>
   <input id="kw" type="text" placeholder="Boş bırakırsanız sistem otomatik üretir (giriş, kayıt, güncel adres, yeni adres...)" autocomplete="off">
   <div id="autoprev" class="autoprev" hidden></div>
   <div class="hint">Orijinal adresi yazdığınızda sistem giriş, kayıt, güncel giriş, yeni adres, destek ve geniş sayı kuşağını otomatik ekler.</div>
  </div>

  <div>
   <label for="fakesamples">Sahte site / sahte yönlendirme örnekleri (kalıcı kaydedilir)</label>
   <textarea id="fakesamples" rows="4" placeholder="Daha önce saptadığınız sahte siteleri veya sahte yönlendirme yapan linkleri buraya yapıştırın (her satıra bir link)&#10;https://sahte-site1.com/giris&#10;https://yonlendirme-ornegi.com/tıkla"></textarea>
   <div class="hint">Bu alana yapıştırdığınız örnekler kalıcı hafızaya kaydedilir; sonraki taramalarda bunlara benzer yeni adresler ve yönlendirmeler otomatik aranır.</div>
  </div>

  <div class="grid2">
    <div>
     <label for="depth">Tarama derinliği</label>
     <select id="depth" style="width:100%;min-height:54px"><option value="1">Hızlı: az aday, kısa süre</option><option value="2" selected>Standart: dengeli</option><option value="3">Derin: en çok sorgu &amp; sahte kopya/yönlendirme adayı</option></select>
     <div class="hint">Derin taramada çok daha fazla arama sorgusu, sayısal kuşak, yönlendirme zinciri ve sahte kopya varyasyonu üretilir.</div>
    </div><div></div>
   </div>

   <details id="manual">
    <summary>Tarayıcıdan bulduğum linkleri / hesapları yapıştır ve kontrol et (isteğe bağlı)</summary>
    <div class="hint" style="margin:10px 0">Aşağıdaki arama motoru bağlantıları sorgunu tarayıcıda açar. Bulduğun sahte siteleri, yönlendirmeleri veya Telegram/X linklerini aşağıya yapıştır.</div>
    <div id="qlinks"></div>
    <textarea id="manualurls" rows="5" placeholder="Her satıra bir link veya domain&#10;https://sahte-site.com/giris&#10;https://t.me/sahtekanal&#10;https://x.com/sahtehesap"></textarea>
   </details>

   <div class="foot">
   <label class="chk"><input id="fp" type="checkbox" checked> Sayfa içeriklerini, sahte bahsetmeleri ve kopya benzerliğini karşılaştır</label>
   <button id="go" type="submit">Taramayı başlat</button>
  </div>
 </form>

 <p id="msg" role="alert"></p>

 <div id="prog" hidden>
  <div class="pmeta"><span id="stage">Başlatılıyor</span><span class="t" id="cnt"></span></div>
  <div id="bar"><i></i></div>
 </div>

 <section id="out" hidden>
  <div class="meta-bar">
   <span id="orig"></span>
   <span id="engine"></span>
  </div>
  <div class="modstrip">
   <span class="modchip">Kilitli Hedef Kapsamı: Aktif</span>
   <span class="modchip">Geniş Sayı Kuşağı (-6..+25): Aktif</span>
   <span class="modchip">Yönlendirme &amp; Köprü Zinciri: Aktif</span>
   <span class="modchip">Sahte Kopya &amp; Bahsetme Analizi: Aktif</span>
   <span class="modchip">Yapay Zeka &amp; Tehdit İstihbaratı: Aktif</span>
  </div>

  <div class="stats" id="stats"></div>

  <div id="social-sec" hidden>
   <div class="sechead">
    <h2>Sahte Telegram &amp; X (Twitter) hesapları ve sosyal yönlendirmeler <span class="t" id="soct"></span></h2>
    <select id="socf">
     <option value="all">Tüm sosyal medya bulguları</option>
     <option value="danger">Yalnızca sahte / tehlikeli</option>
     <option value="telegram">Yalnızca Telegram</option>
     <option value="twitter">Yalnızca X (Twitter)</option>
     <option value="safe">Resmi hesaplar</option>
    </select>
   </div>
   <div class="cards" id="socrows"></div>
  </div>

  <div id="search-sec" hidden>
   <div class="sechead">
    <h2>Arama sonuçları, sahte yönlendirmeler, kopyalar ve bahsetmeler <span class="t" id="sct"></span></h2>
    <select id="sf">
     <option value="all">Tüm sonuçlar</option>
     <option value="danger">Yalnızca tehlikeli</option>
     <option value="warning">Yalnızca şüpheli</option>
     <option value="safe">Yalnızca güvenilir</option>
    </select>
   </div>
   <div class="cards" id="srows"></div>
  </div>

  <h2 id="sum"></h2>
  <div class="tools">
   <label class="t" for="min">Filtre:</label>
   <select id="min">
    <option value="0">Tüm kayıtlı domainler</option>
    <option value="25" selected>Benzer / şüpheli domainler (25+)</option>
    <option value="35">Orta ve yüksek risk (35+)</option>
    <option value="60">Yalnızca yüksek risk (60+)</option>
   </select>
   <button class="ghost" id="copy" type="button">Adresleri kopyala</button>
   <button class="ghost" id="csv" type="button">CSV indir</button>
   <button class="ghost" id="jsonbtn" type="button">JSON indir</button>
  </div>
  <div class="wrap"><table><thead><tr><th>Risk</th><th>Adres</th><th>Teknik</th><th>Benzerlik</th><th>Kanıtlar</th><th></th></tr></thead><tbody id="rows"></tbody></table></div>

  <section id="rp" hidden>
   <h2 id="rh" style="margin-top:0"></h2>
   <p class="t" id="rinfo"></p>
   <textarea id="rtext" rows="10"></textarea>
   <div class="tools">
    <button id="rcopy" type="button">Metni kopyala</button>
    <button class="ghost" id="rmark" type="button">Gönderdim, kaydet</button>
    <button class="ghost" id="ralive" type="button">Hâlâ yayında mı?</button>
    <span class="t" id="rstat"></span>
   </div>
   <div class="t">Bildirim kanalları: <a href="https://www.ihbarweb.org.tr/" target="_blank" rel="noopener">İhbarWeb</a> · <a href="https://www.usom.gov.tr/ihbar-bildir.html" target="_blank" rel="noopener">USOM</a> · <a href="https://safebrowsing.google.com/safebrowsing/report_phish/" target="_blank" rel="noopener">Google Safe Browsing</a></div>
  </section>

  <p class="note-foot">Risk skoru olasılık göstergesidir, kesin hüküm değildir; bildirim öncesi kanıtları doğrulayın.</p>
 </section>
</main>
<script>
const $=s=>document.querySelector(s);let job=null,rows=[],srows=[],socrows=[];
const isCom=d=>String(d||'').trim().toLowerCase().replace(/^www\./,'').endsWith('.com');
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const msg=t=>$('#msg').textContent=t||'';
function truncVariants(stem){
 const s=String(stem||'').toLowerCase().replace(/[^a-z0-9]/g,'');
 if(s.length<5)return [];
 const out=[s.slice(0,-1)];
 for(let i=2;i<s.length-1;i++){
  const c=s.slice(0,i)+s.slice(i+1);
  if(c.length>=4&&!out.includes(c)&&c!==s)out.push(c);
 }
 return out.slice(0,4);
}
function autoKwsFromInput(){
 const raw=$('#url').value.trim().toLowerCase().replace(/^https?:\/\//,'').replace(/^www\./,'').split('/')[0].split('.')[0];
 const m=raw.match(/^([a-z][a-z0-9-]*?)([0-9]{1,6})$/);
 const stem=m?m[1].replace(/-+$/,''):raw;
 const num=m?m[2]:'';
 if(!stem||stem.length<2)return [];
 const list=[stem+' giriş',stem+' kayıt',stem+' güncel giriş',stem+' yeni giriş',stem+' güncel adres',stem+' yeni adres',stem+' tıkla giriş',stem+' destek',stem+' mobil giriş',stem+' telegram'];
 if(num)list.unshift(stem+num,stem+' '+num,stem+(+num+1),stem+(+num+2),stem+(+num-1));
 for(const tr of truncVariants(stem)){
  list.push(tr+' giriş',tr+' güncel giriş');
 }
 return [...new Set(list)];
}
function qlinks(){
 const userKws=$('#kw').value.split(',').map(s=>s.trim()).filter(Boolean);
 const autoKws=autoKwsFromInput();
 const prev=$('#autoprev');
 if(autoKws.length){prev.hidden=false;prev.innerHTML='<strong>Otomatik üretilen anahtar kelimeler:</strong> '+esc(autoKws.join(', '))}else{prev.hidden=true}
 const kws=userKws.length?userKws:autoKws;
 const E=[['Google','https://www.google.com/search?hl=tr&gl=tr&q='],['Bing','https://www.bing.com/search?setlang=tr&q='],['Yahoo','https://search.yahoo.com/search?p='],['DuckDuckGo','https://html.duckduckgo.com/html/?q='],['Telegram','https://www.google.com/search?q=site:t.me+'],['X/Twitter','https://www.google.com/search?q=site:x.com+']];
 $('#qlinks').innerHTML=kws.length?kws.slice(0,8).map(k=>'<div class="qrow"><span class="t">'+esc(k)+':</span>'+E.map(([n,u])=>'<a class="qa" target="_blank" rel="noopener noreferrer" href="'+u+encodeURIComponent(k)+'">'+n+'</a>').join('')+'</div>').join(''):'<span class="t">Önce kilitli orijinal site adresini girin.</span>';
}
$('#url').oninput=qlinks;$('#kw').oninput=qlinks;qlinks();
$('#f').onsubmit=async e=>{
 e.preventDefault();
 const url=$('#url').value.trim();
 if(!url){msg('Lütfen tanımlı orijinal sitenin adresini girin (örneğin site.com).');return}
 msg('');$('#go').disabled=true;$('#out').hidden=true;$('#social-sec').hidden=true;$('#search-sec').hidden=true;$('#rp').hidden=true;
 $('#prog').hidden=false;$('#stage').textContent='Başlatılıyor';$('#cnt').textContent='';$('#bar i').style.width='0';
 const r=await fetch('/api/scan',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({url,keywords:$('#kw').value,own:$('#own').value,official_tg:$('#tg').value,official_x:$('#tw').value,fake_samples:$('#fakesamples').value,fetch_pages:$('#fp').checked,depth:$('#depth').value,manual:$('#manualurls').value})});
 const j=await r.json();
 if(!r.ok){msg(j.error);$('#go').disabled=false;$('#prog').hidden=true;return}
 $('#fakesamples').value='';
 job=j.id;poll();
};
async function poll(){
 const j=await (await fetch('/api/job?id='+job)).json();
 if(j.status==='running'){
  $('#stage').textContent=j.stage;
  if(j.total){$('#cnt').textContent=j.done+' / '+j.total;$('#bar i').style.width=(100*j.done/j.total)+'%'}
  setTimeout(poll,1200);return;
 }
 $('#go').disabled=false;$('#prog').hidden=true;
 if(j.status==='error'){msg(j.error);return}
 rows=(j.results||[]).filter(r=>isCom(r.domain));
 srows=(j.search_hits||[]).filter(x=>isCom(x.final_domain||x.domain));
 socrows=j.social_accounts||[];
 const offTg=(j.official_social?.telegram||[]).map(h=>'@'+h).join(', ');
 const offTw=(j.official_social?.twitter||[]).map(h=>'@'+h).join(', ');
 $('#orig').innerHTML='Hedef: <strong>'+esc(j.original.domain)+'</strong>'+(offTg?' · Resmi TG: <strong>'+esc(offTg)+'</strong>':'')+(offTw?' · Resmi X: <strong>'+esc(offTw)+'</strong>':'');
 $('#engine').innerHTML='Arama Motoru: <strong>'+(j.search_engine||'Bing / DDG / Yahoo')+'</strong>'+(j.stats?' · Oto-kelime: <strong>'+(j.stats.auto_keywords||0)+'</strong> · Kayıtlı örnek: <strong>'+j.stats.saved_samples+'</strong> · Üretilen aday: <strong>'+j.stats.candidates+'</strong> · DNS canlı: <strong>'+j.stats.dns_live+'</strong>':'');
 renderStats();renderSocial();renderSearch();render();$('#out').hidden=false;$('#out').scrollIntoView({behavior:'smooth'});
}
function chainHtml(x){
 if(!x.chain||x.chain.length<2)return '';
 return '<ol class="chain">'+x.chain.map(s=>{const i=s.indexOf(': ');return '<li><span class="how">'+esc(s.slice(0,i))+'</span><span>'+esc(s.slice(i+2))+'</span></li>'}).join('')+'</ol>';
}
function evHtml(x){
 if(!x.evidence||!x.evidence.length)return '';
 return '<ul class="evlist">'+x.evidence.map(e=>'<li>'+esc(e)+'</li>').join('')+'</ul>';
}
function renderStats(){
 const ok=r=>!r.redirects_to_original;
 const hi=rows.filter(r=>r.score>=60&&ok(r)).length;
 const bad=srows.filter(x=>x.status==='danger').length;
 const fakeSoc=socrows.filter(x=>x.status==='danger').length;
 $('#stats').innerHTML=[['Yüksek riskli sahte domain',hi,'danger'],['Sahte Telegram / X hesabı',fakeSoc,'danger'],['Sahte kopya / yönlendirme / bahsetme',bad,'danger'],['İncelenen web & sosyal kayıt',srows.length+socrows.length,'safe']]
  .map(([l,n,c])=>`<div class="stat ${c}"><b>${n}</b><span>${l}</span></div>`).join('');
}
function renderSocial(){
 if(!socrows.length){$('#social-sec').hidden=true;return}
 $('#social-sec').hidden=false;
 const f=$('#socf').value;
 const v=socrows.filter(x=>f==='all'||x.status===f||x.platform===f);
 $('#soct').textContent='('+v.length+' / '+socrows.length+')';
 $('#socrows').innerHTML=v.map(x=>`<article class="card ${esc(x.status)}">
  <div class="ch"><span class="tag ${esc(x.status)}">${esc(x.label)}</span><span class="plat">${x.platform==='telegram'?'TELEGRAM':'X (TWITTER)'}</span><span class="src">${esc(x.source||'web')}</span><span class="risk">Risk ${esc(x.risk)}</span></div>
  <h3>${esc(x.url)} (@${esc(x.handle)})</h3>
  ${x.title&&x.title!==x.url?'<div class="dom">Başlık: '+esc(x.title)+'</div>':''}
  <p class="why">${esc(x.reason)}</p>
  ${x.desc?'<div class="t" style="margin-top:8px">Açıklama: '+esc(x.desc)+'</div>':''}
  ${(x.external_links&&x.external_links.length)?'<div class="t" style="margin-top:6px">Yönlendirme bağlantıları: '+x.external_links.map(esc).join(' , ')+'</div>':''}
  <div class="t" style="margin-top:8px">Sorgu / kaynak: ${esc(x.keyword||'-')}</div></article>`).join('')||'<p class="t">Bu filtreyle eşleşen sosyal medya kaydı yok.</p>';
}
$('#socf').onchange=renderSocial;
function renderSearch(){
 if(!srows.length){$('#search-sec').hidden=true;return}
 $('#search-sec').hidden=false;
 const f=$('#sf').value,v=srows.filter(x=>f==='all'||x.status===f);
 $('#sct').textContent='('+v.length+' / '+srows.length+')';
 $('#srows').innerHTML=v.map(x=>{
  const targetUrl=x.final_url||x.url||'';
  const targetDom=x.final_domain||x.domain||'';
  return `<article class="card ${esc(x.status)}">
   <div class="ch"><span class="tag ${esc(x.status)}">${esc(x.label)}</span>${x.intel_class?'<span class="icls">'+esc(x.intel_class)+'</span>':''}${x.history_status?'<span class="src">'+esc(x.history_status)+'</span>':''}<span class="src">${esc(x.source||'web')}</span><span class="risk">Risk ${esc(x.risk)}</span></div>
   <h3>${esc(targetDom||targetUrl)}</h3>
   <div class="dom">Bağlantı: ${esc(targetUrl)}</div>
   ${x.url&&x.final_url&&x.url!==x.final_url?'<div class="dom">İlk adres: '+esc(x.url)+' &rarr; Hedef: '+esc(x.final_url)+'</div>':''}
   ${x.target_brand?'<div class="t" style="margin-top:6px">Taklit/hedef marka: <strong>'+esc(x.target_brand)+'</strong>'+(x.redirected_host?' · Yönlenilen domain: <strong>'+esc(x.redirected_host)+'</strong>':'')+(typeof x.hops==='number'?' · Adım: <strong>'+esc(x.hops)+'</strong>':'')+(x.first_seen?' · İlk görülme: <strong>'+esc(x.first_seen)+'</strong>':'')+'</div>':''}
   <p class="why">${esc(x.reason)}</p>${evHtml(x)}${chainHtml(x)}
   <div class="t" style="margin-top:10px">Sorgu: ${esc(x.keyword||'-')}</div></article>`;
 }).join('')||'<p class="t">Bu filtreyle eşleşen sonuç yok.</p>';
}
$('#sf').onchange=renderSearch;
const col=s=>s>=60?'var(--red)':s>=30?'var(--amber)':'var(--grey)';
const shown=()=>rows.filter(r=>isCom(r.domain)&&r.score>=+$('#min').value&&!r.redirects_to_original);
function render(){
 const v=shown();
 $('#sum').textContent=v.length?`Sahte domain adayları (${v.length})`:'Sahte domain adayları (0)';
 $('#rows').innerHTML=v.map(r=>`<tr>
  <td><span class="rk" style="--c:${col(r.score)}">${r.score}</span></td>
  <td><span class="dom">${esc(r.domain)}</span>${r.new?'<span class="new">yeni</span>':''}${r.history_status?'<div class="t">'+esc(r.history_status)+'</div>':''}${r.intel_class?'<div class="t">'+esc(r.intel_class)+'</div>':''}${r.final_url?'<div class="t">'+esc(r.final_url)+'</div>':''}${r.has_password?'<div class="t">şifre formu tespit edildi</div>':''}</td>
  <td class="t">${esc(r.technique)}</td>
  <td>${((r.similarity||0)*100).toFixed(0)}%</td>
  <td class="t">${(r.why||[]).map(esc).join('<br>')||esc(r.notes)}${r.title?'<br><i>'+esc(r.title)+'</i>':''}</td>
  <td><button class="ghost" data-d="${esc(r.domain)}">Şikayet hazırla</button></td>
 </tr>`).join('') || '<tr><td colspan="6" class="t">Seçilen risk filtresiyle eşleşen kayıt bulunamadı.</td></tr>';
}
$('#min').onchange=()=>{render();renderStats()};
let cur='';
$('#rows').onclick=async e=>{
 const d=e.target.dataset.d;if(!d)return;cur=d;
 $('#rstat').textContent='';$('#rp').hidden=false;$('#rh').textContent=d+' için şikayet taslağı';$('#rtext').value='Hazırlanıyor...';
 const j=await (await fetch('/api/report?id='+job+'&domain='+encodeURIComponent(d))).json();
 $('#rtext').value=j.draft;
 $('#rinfo').textContent='Şablon metin. Göndermeden önce kontrol edin. '+(j.abuse.length?'Abuse: '+j.abuse.join(', ')+'. ':'')+(j.reported?'Daha önce kaydedildi: '+j.reported+'.':'');
 $('#rp').scrollIntoView({behavior:'smooth'});
};
$('#rcopy').onclick=async()=>{await navigator.clipboard.writeText($('#rtext').value);$('#rstat').textContent='Kopyalandı'};
$('#rmark').onclick=async()=>{const j=await (await fetch('/api/mark',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({domain:cur})})).json();$('#rstat').textContent='Kaydedildi: '+j.date};
$('#ralive').onclick=async()=>{$('#rstat').textContent='Kontrol ediliyor...';const j=await (await fetch('/api/alive?domain='+encodeURIComponent(cur))).json();$('#rstat').textContent=j.alive?'DNS kaydı aktif.':'DNS kaydı bulunamadı.'};
$('#copy').onclick=async()=>{await navigator.clipboard.writeText(shown().map(r=>r.domain).join('\n'));$('#copy').textContent='Kopyalandı';setTimeout(()=>$('#copy').textContent='Adresleri kopyala',1500)};
$('#csv').onclick=()=>location.href='/api/csv?id='+job;
$('#jsonbtn').onclick=()=>location.href='/api/json?id='+job;
</script></body></html>"""

PAGE = PAGE_TEMPLATE.replace("__M_LOGO_SVG__", M_LOGO_SVG)

FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 96">'
    '<polygon points="18,6 60,48 60,64 18,43" fill="#ffc812"/>'
    '<polygon points="18,6 18,43 29,48 29,88 18,92" fill="#f2aa05"/>'
    '<polygon points="29,48 47,57 29,88" fill="#ffe46b"/>'
    '<polygon points="102,6 60,48 60,64 102,43" fill="#ffc812"/>'
    '<polygon points="102,6 102,43 91,48 91,88 102,92" fill="#f2aa05"/>'
    '<polygon points="91,48 73,57 91,88" fill="#ffe46b"/>'
    "</svg>"
)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, body, ctype="application/json", code=200, headers=None):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype + "; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Cache-Control", "no-store")
        if ctype == "text/html":
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        job = JOBS.get(parse_qs(u.query).get("id", [""])[0])
        if u.path == "/":
            return self.send(PAGE, "text/html")
        if u.path in ("/logo.svg", "/static/logo.svg"):
            if LOGO_FILE.exists():
                return self.send(LOGO_FILE.read_bytes(), "image/svg+xml")
            return self.send(FAVICON_SVG, "image/svg+xml")
        dom = parse_qs(u.query).get("domain", [""])[0]
        if u.path == "/api/alive" and valid_domain(dom):
            return self.send(json.dumps({"alive": bool(dw.resolve(valid_domain(dom)))}))
        if u.path == "/api/report" and job and valid_domain(dom):
            return self.send(json.dumps(build_report(job, valid_domain(dom))))
        if u.path == "/api/job" and job:
            return self.send(json.dumps(job))
        if u.path == "/api/json" and job and job.get("status") == "done":
            payload = {
                "original": job.get("original"),
                "stats": job.get("stats"),
                "search_engine": job.get("search_engine"),
                "results": job.get("results"),
                "search_hits": job.get("search_hits"),
                "social_accounts": job.get("social_accounts"),
            }
            return self.send(
                json.dumps(payload, ensure_ascii=False, indent=2),
                "application/json",
                headers={"Content-Disposition": "attachment; filename=aegiswatch_istihbarat.json"},
            )
        if u.path == "/api/csv" and job and job.get("results") is not None:
            buf = io.StringIO()
            w = csv.DictWriter(buf, fieldnames=CSV_FIELDS, extrasaction="ignore")
            w.writeheader()
            w.writerows(job["results"])
            return self.send(
                "\ufeff" + buf.getvalue(),
                "text/csv",
                headers={"Content-Disposition": "attachment; filename=sahte_domainler.csv"},
            )
        self.send('{"error":"bulunamadı"}', code=404)

    def do_POST(self):
        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return self.send('{"error":"Geçersiz içerik uzunluğu"}', code=400)
        if content_length < 0 or content_length > 65536:
            return self.send('{"error":"İstek boyutu sınırı aşıldı"}', code=413)
        path = urlparse(self.path).path
        if path == "/api/mark":
            d = valid_domain(json.loads(self.rfile.read(content_length) or b"{}").get("domain", ""))
            if not d:
                return self.send("{}", code=400)
            m = json.loads(REPORTED.read_text()) if REPORTED.exists() else {}
            m.setdefault(d, datetime.now().strftime("%Y-%m-%d"))
            REPORTED.write_text(json.dumps(m))
            return self.send(json.dumps({"date": m[d]}))
        if path != "/api/scan":
            return self.send("{}", code=404)
        try:
            data = json.loads(self.rfile.read(content_length) or b"{}")
            url = str(data.get("url", "")).strip()
            kws = [re.sub(r"[^\w\s-]", "", k.lower()).strip() for k in str(data.get("keywords", "")).split(",")]
            own = [valid_domain(o.strip()) for o in str(data.get("own", "")).split(",")]
            own = [o for o in own if o][:50]
            kws = [k for k in kws if k][:20]
            official_tg = str(data.get("official_tg", "")).strip()[:500]
            official_x = str(data.get("official_x", "")).strip()[:500]
            fake_samples_raw = [ln.strip() for ln in str(data.get("fake_samples", "")).splitlines()[:200] if ln.strip()]
            manual = []
            for ln in str(data.get("manual", "")).splitlines()[:300]:
                ln = ln.strip()
                if not ln or " " in ln:
                    continue
                u = ln if "://" in ln else "http://" + ln
                h = urlparse(u).hostname
                if h and "." in h:
                    manual.append(u)
            manual = list(dict.fromkeys(manual))[:100]
        except Exception:
            return self.send('{"error":"Geçersiz istek"}', code=400)
        if not url:
            return self.send('{"error":"Adres boş"}', code=400)
        if not valid_domain(url):
            return self.send(json.dumps({"error": "Geçerli bir domain veya URL girin."}, ensure_ascii=False), code=400)
        finished = [key for key, value in JOBS.items() if value.get("status") in ("done", "error")]
        for key in finished[:-19]:
            JOBS.pop(key, None)
        try:
            depth = max(1, min(3, int(data.get("depth", 2))))
        except (TypeError, ValueError):
            depth = 2
        jid = uuid.uuid4().hex[:12]
        JOBS[jid] = {"id": jid, "status": "running", "stage": "Başlatılıyor", "total": 0, "done": 0}
        threading.Thread(
            target=run_job,
            args=(jid, url, kws, bool(data.get("fetch_pages", True)), own, depth, manual, official_tg, official_x, fake_samples_raw),
            daemon=True,
        ).start()
        self.send(json.dumps({"id": jid}))


def main():
    ap = argparse.ArgumentParser(description="Sahte domain tarayıcı (web arayüzü)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    port = int(os.environ.get("PORT", a.port))
    host = "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1"
    if not os.environ.get("PORT"):
        url = f"http://127.0.0.1:{port}"
        print(f"[+] Arayüz hazır: {url}   (durdurmak için Ctrl+C)")
        if not a.no-browser:
            webbrowser.open(url)
    else:
        print(f"[+] Sunucu başlatılıyor: {host}:{port}")
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
