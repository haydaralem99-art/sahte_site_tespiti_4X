#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""aegis_core.py - kanıt arşivi, açıklanabilir risk motoru, cloaking testi, değişiklik takibi ve zamanlanmış izleme.

Tek başına da kullanılabilir (kendi AegisWatch kodunuzdan `import aegis_core`), Malt AI'a araç olarak da bağlanır.
Yalnızca standart kütüphane; gerçek tarayıcı testi için isteğe bağlı Playwright (pip install playwright && playwright install chromium)."""
import hashlib, ipaddress, json, os, re, socket, sqlite3, threading, time
from datetime import datetime, timezone
from difflib import SequenceMatcher
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

UA_DESK = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
UA_MOB = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
PROFILES = {"masaustu": dict(ua=UA_DESK, vp=(1366, 800), referer=None, mobile=False),
            "mobil_google": dict(ua=UA_MOB, vp=(390, 844), referer="https://www.google.com/", mobile=True)}
TWO = ("com.tr", "net.tr", "org.tr", "gov.tr", "co.uk", "com.au")
NEUTRAL = {"facebook.com", "instagram.com", "x.com", "twitter.com", "t.me", "youtube.com", "tiktok.com", "linkedin.com", "wikipedia.org",
           "google.com", "reddit.com", "sikayetvar.com", "eksisozluk.com", "web.archive.org", "github.com"}
PARKED = re.compile(r"domain (?:is )?for sale|buy this domain|satılık domain|parked|sedoparking|this domain may be|hugedomains|dan\.com|afternic|domain satışta", re.I)
CARD = re.compile(r"card.?number|kart.?no|cvv|cvc|iban|son kullanma", re.I)
_FOLD = str.maketrans("ıİşŞçÇğĞüÜöÖ", "iIsScCgGuUoO")
_HOMO = str.maketrans({"0": "o", "1": "l", "3": "e", "5": "s", "4": "a", "7": "t", "@": "a"})
VERDICT_TR = {"resmi": "Resmi / güvenilir", "orijinale_yonleniyor": "Orijinale yönleniyor", "sahte_dogrulandi": "SAHTE (çok kanıtla doğrulandı)",
              "supheli_yuksek": "Yüksek şüphe", "supheli": "Şüpheli", "dusuk_risk": "Düşük risk", "park": "Park / boş sayfa",
              "alakasiz": "Alakasız", "sosyal_veya_haber": "Sosyal medya / haber (ayrıca incele)", "erisilemedi": "Erişilemedi"}


# ------------------------------------------------------------------ yardımcılar
def now_iso(): return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
def fold(s): return (s or "").translate(_FOLD).lower()


def reg_domain(host):
    host = (host or "").lower().removeprefix("www."); p = host.split(".")
    if len(p) >= 3 and ".".join(p[-2:]) in TWO: return ".".join(p[-3:])
    return ".".join(p[-2:]) if len(p) >= 2 else host


def skeleton(s): return re.sub(r"[^a-z0-9]", "", fold(s).translate(_HOMO).replace("rn", "m").replace("vv", "w"))


def allow_private(): return os.environ.get("AEGIS_ALLOW_PRIVATE") == "1" or os.environ.get("MALT_ALLOW_PRIVATE") == "1"


def is_private(host):
    try: return any(not ipaddress.ip_address(i[4][0].split("%")[0]).is_global for i in socket.getaddrinfo(host, None))
    except Exception: return True


class _NoRedir(HTTPRedirectHandler):
    def redirect_request(self, *a, **k): return None

_op = build_opener(_NoRedir)
_META = re.compile(r'<meta[^>]+http-equiv=["\']?refresh["\']?[^>]*content=["\'][^"\']*?url\s*=\s*([^"\'>\s]+)', re.I)
_JS = [re.compile(r'location(?:\.href)?\s*=\s*["\']([^"\']+)["\']', re.I), re.compile(r'location\.(?:replace|assign)\(\s*["\']([^"\']+)["\']', re.I)]


class Doc(HTMLParser):
    def __init__(s):
        super().__init__(convert_charrefs=True); s.title = ""; s.chunks = []; s.forms = []; s._f = None; s._ti = False; s._skip = 0; s.pw = False
    def handle_starttag(s, t, a):
        a = dict(a)
        if t == "title": s._ti = True
        elif t in ("script", "style", "noscript", "template"): s._skip += 1
        elif t == "form": s._f = dict(action=a.get("action") or "", method=(a.get("method") or "get").lower(), pw=False, card=False); s.forms.append(s._f)
        elif t == "input":
            ty = (a.get("type") or "text").lower()
            if ty == "password":
                s.pw = True
                if s._f is not None: s._f["pw"] = True
            if s._f is not None and CARD.search(" ".join(str(v) for v in a.values())): s._f["card"] = True
    def handle_endtag(s, t):
        if t == "title": s._ti = False
        elif t in ("script", "style", "noscript", "template"): s._skip = max(0, s._skip - 1)
        elif t == "form": s._f = None
    def handle_data(s, d):
        if s._ti: s.title += d
        elif not s._skip and d.strip(): s.chunks.append(" ".join(d.split()))


def trace(url, max_hops=8, timeout=10):
    """HTTP + meta refresh + JS yönlendirmelerini izler. -> (zincir, html, durum, hata)"""
    chain, seen, how = [], set(), "start"
    for _ in range(max_hops):
        host = urlparse(url).hostname or ""
        chain.append(dict(url=url, how=how))
        if urlparse(url).scheme not in ("http", "https") or not host: chain[-1]["how"] = "engellendi"; return chain, "", 0, "geçersiz adres"
        if not allow_private() and is_private(host): chain[-1]["how"] = "engellendi"; return chain, "", 0, "özel/yerel ağ adresi engellendi"
        if url in seen: chain[-1]["how"] = "dongu"; return chain, "", 0, "yönlendirme döngüsü"
        seen.add(url); body, nxt, code = b"", None, 0
        try:
            r = _op.open(Request(url, headers={"User-Agent": UA_DESK, "Accept-Language": "tr-TR,tr;q=0.9"}), timeout=timeout)
            code, body = r.status, r.read(400_000)
        except HTTPError as e:
            code = e.code
            if 300 <= code < 400 and e.headers.get("Location"): nxt, how = urljoin(url, e.headers["Location"]), f"http{code}"
            else: body = e.read(400_000)
        except Exception as e:
            return chain, "", 0, f"{type(e).__name__}: {str(getattr(e, 'reason', e))[:80]}"
        html = body.decode("utf-8", "replace")
        if not nxt:
            m = _META.search(html)
            if m: nxt, how = urljoin(url, m.group(1)), "meta"
            else:
                for rx in _JS:
                    m = rx.search(html)
                    if m and not m.group(1).startswith(("#", "javascript")): nxt, how = urljoin(url, m.group(1)), "js"; break
        if not nxt: return chain, html, code, ""
        url = nxt
    return chain, "", 0, "çok fazla yönlendirme"


def summarize_page(html, final_url):
    d = Doc(); d.feed(html or ""); text = " ".join(d.chunks)
    forms = [dict(f, action_host=urlparse(urljoin(final_url, f["action"])).hostname or "") for f in d.forms]
    return dict(title=" ".join(d.title.split())[:150], text=text[:20000], forms=forms, has_pw=d.pw or any(f["pw"] for f in d.forms),
                has_card=any(f["card"] for f in d.forms) or bool(CARD.search(html or "")), parked=bool(PARKED.search((d.title + " " + text[:1500]))))


def jaccard(a, b):
    sh = lambda w: {" ".join(w[i:i + 3]) for i in range(max(len(w) - 2, 0))}
    A, B = sh(re.findall(r"\w+", a.lower())), sh(re.findall(r"\w+", b.lower()))
    return len(A & B) / len(A | B) if A and B else 0.0


def lookalike(host, officials, brand):
    reg = reg_domain(host)
    if reg in {reg_domain(o) for o in officials}: return 0.0, ""
    lab = skeleton(reg.split(".")[0])
    names = {skeleton(reg_domain(o).split(".")[0]) for o in officials} | ({skeleton(brand)} if brand else set())
    for o in names:
        if len(o) < 3: continue
        if lab == o: return 0.95, f"Alan adı «{reg}» resmi isimle görsel olarak aynı (karakter taklidi)"
        if o in lab and len(o) >= 4: return 0.8, f"Alan adı «{reg}» marka adını («{o}») içeriyor ama resmi adreslerden biri değil"
        r = SequenceMatcher(None, lab, o).ratio()
        if r >= 0.84: return 0.7, f"Alan adı «{reg}» resmi adrese çok benziyor (%{int(r * 100)})"
    return 0.0, ""


# ------------------------------------------------------------------ tarayıcı ziyareti
def browser_available():
    try: import playwright.sync_api  # noqa
    except Exception: return False
    return True


def browser_visit(url, profiles, shot_dir):
    """Gerçek tarayıcıda her profille ziyaret eder: son adres, zincir, metin, form, ekran görüntüsü."""
    from playwright.sync_api import sync_playwright
    out, os.makedirs(shot_dir, exist_ok=True)
    out = {}
    with sync_playwright() as pw:
        try: br = pw.chromium.launch()
        except Exception as e: return {n: dict(error=f"tarayıcı açılamadı: {str(e)[:90]}") for n in profiles}
        for name in profiles:
            pf = PROFILES[name]; res = dict(error="")
            ctx = br.new_context(user_agent=pf["ua"], viewport=dict(width=pf["vp"][0], height=pf["vp"][1]), locale="tr-TR", is_mobile=pf["mobile"], has_touch=pf["mobile"])
            page = ctx.new_page()
            def guard(route):
                h = urlparse(route.request.url).hostname or ""
                if not allow_private() and h and is_private(h): route.abort()
                else: route.continue_()
            page.route("**/*", guard)
            try:
                resp = page.goto(url, wait_until="load", timeout=30000, referer=pf["referer"]); page.wait_for_timeout(1500)
                reqs, r = [], resp.request if resp else None
                while r: reqs.append(r.url); r = r.redirected_from
                chain = [dict(url=u, how="start" if i == 0 else "http") for i, u in enumerate(reversed(reqs))] or [dict(url=url, how="start")]
                if page.url.rstrip("/") != chain[-1]["url"].rstrip("/"): chain.append(dict(url=page.url, how="js/meta"))
                html = page.content(); s = summarize_page(html, page.url)
                s["text"] = (page.evaluate("document.body?document.body.innerText:''") or "")[:20000]
                s["has_pw"] = s["has_pw"] or bool(page.query_selector("input[type=password]"))
                fn = f"{time.strftime('%Y%m%d_%H%M%S')}_{re.sub(r'[^a-z0-9.]', '', (urlparse(page.url).hostname or 'x').lower())}_{name}.png"
                path = os.path.join(shot_dir, fn); page.screenshot(path=path)
                res.update(s, final_url=page.url, chain=chain, status=resp.status if resp else 0, shot=fn, shot_sha256=hashlib.sha256(open(path, "rb").read()).hexdigest())
            except Exception as e:
                res["error"] = f"{type(e).__name__}: {str(e)[:100]}"
            ctx.close(); out[name] = res
        br.close()
    return out


# ------------------------------------------------------------------ çekirdek
class Core:
    def __init__(self, data_dir):
        self.dir = data_dir; self.shots = os.path.join(data_dir, "kanit"); os.makedirs(self.shots, exist_ok=True)
        self.lock = threading.Lock(); self.db = sqlite3.connect(os.path.join(data_dir, "aegis.db"), check_same_thread=False)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS obs(id INTEGER PRIMARY KEY, url TEXT, ts REAL, data TEXT);
        CREATE TABLE IF NOT EXISTS finding(id INTEGER PRIMARY KEY, url TEXT, ts REAL, verdict TEXT, score INT, reasons TEXT, obs_id INT);
        CREATE TABLE IF NOT EXISTS watch(id INTEGER PRIMARY KEY, url TEXT UNIQUE, brand TEXT, officials TEXT, every_min INT, next_run REAL, active INT DEFAULT 1);
        CREATE TABLE IF NOT EXISTS alert(id INTEGER PRIMARY KEY, ts REAL, url TEXT, sev TEXT, msg TEXT, read INT DEFAULT 0);
        CREATE TABLE IF NOT EXISTS allow(host TEXT PRIMARY KEY);""")
        self._base = {}

    def q(self, sql, a=(), one=False, write=False):
        with self.lock:
            cur = self.db.execute(sql, a)
            if write: self.db.commit(); return cur.lastrowid
            rows = cur.fetchall(); return (rows[0] if rows else None) if one else rows

    def baseline(self, officials):
        """Resmi sitenin metni (bir saat önbellek). Benzerlik karşılaştırması için."""
        texts = []
        for o in officials:
            u = o if "://" in o else "https://" + o; c = self._base.get(u)
            if not c or time.time() - c[0] > 3600:
                ch, html, st, err = trace(u); c = (time.time(), summarize_page(html, ch[-1]["url"])["text"] if html else ""); self._base[u] = c
            texts.append(c[1])
        return " ".join(texts)

    def investigate(self, url, brand="", officials=(), use_browser=True, cloak_test=True):
        url = url if "://" in url else "http://" + url
        officials = [o for o in officials if o]
        profiles = {}
        chain, html, st, err = trace(url)
        fin = chain[-1]["url"] if chain else url
        profiles["http"] = dict(error=err, chain=chain, status=st, final_url=fin, **(summarize_page(html, fin) if html else dict(title="", text="", forms=[], has_pw=False, has_card=False, parked=False)))
        if use_browser and browser_available():
            for n, r in browser_visit(url, ["masaustu", "mobil_google"] if cloak_test else ["masaustu"], self.shots).items(): profiles[n] = r
        obs = dict(url=url, ts=now_iso(), profiles=profiles)
        obs["primary"] = next((n for n in ("masaustu", "http") if n in profiles and not profiles[n].get("error")), "http")
        for p in profiles.values():
            p["text_hash"] = hashlib.sha256((p.get("text") or "").encode()).hexdigest()[:16]
            p["text"] = (p.get("text") or "")[:3000]
        oid = self.q("INSERT INTO obs(url,ts,data) VALUES(?,?,?)", (url, time.time(), json.dumps(obs, ensure_ascii=False)), write=True)
        f = self.assess(url, obs, brand, officials)
        fid = self.q("INSERT INTO finding(url,ts,verdict,score,reasons,obs_id) VALUES(?,?,?,?,?,?)", (url, time.time(), f["verdict"], f["score"], json.dumps(f["evidence"], ensure_ascii=False), oid), write=True)
        return dict(f, url=url, obs_id=oid, finding_id=fid, obs=obs)

    def assess(self, url, obs, brand, officials):
        host = urlparse(url).hostname or ""; reg = reg_domain(host); offs = {reg_domain(o if "://" in o else "//" + o) for o in officials}
        offs = {reg_domain(urlparse(o if "://" in o else "//" + o).hostname or o) for o in officials}
        P = obs["profiles"].get(obs["primary"], {}); ev = []
        def out(v, s, why=""):
            return dict(verdict=v, label=VERDICT_TR[v], score=int(s), evidence=ev, categories=len({e["cat"] for e in ev if e["w"] >= 0.3}), summary=why)
        if reg in offs: return out("resmi", 0, "Adres, tanımlı resmi domainlerden biri.")
        if reg in {r[0] for r in self.q("SELECT host FROM allow")}: return out("resmi", 0, "Güvenilir listede.")
        if P.get("error") and not P.get("final_url"): return out("erisilemedi", 0, P["error"])
        final_reg = reg_domain(urlparse(P.get("final_url") or url).hostname or host)
        if final_reg in offs and reg != final_reg:
            return out("orijinale_yonleniyor", 5, f"{reg} adresi resmi siteye ({final_reg}) yönleniyor.")
        if reg in NEUTRAL or final_reg in NEUTRAL: return out("sosyal_veya_haber", 10, "Genel platform: hesap/içerik ayrıca (sosyal medya modülüyle) incelenmeli.")
        text = (P.get("text") or ""); brand_n = skeleton(brand)
        mention = bool(brand_n and brand_n in skeleton(P.get("title", "") + " " + text[:3000]))
        la, why = lookalike(host, officials, brand)
        if la: ev.append(dict(cat="alan_adi", w=round(la * 0.6, 2), text=why))
        sim = jaccard(text, self.baseline(officials)) if officials and text else 0.0
        if sim >= 0.5: ev.append(dict(cat="icerik", w=0.75, text=f"Sayfa metni resmi siteyle %{int(sim * 100)} benzer (kopya olabilir)"))
        elif sim >= 0.25: ev.append(dict(cat="icerik", w=0.45, text=f"Sayfa metni resmi siteyle %{int(sim * 100)} benzer"))
        elif mention: ev.append(dict(cat="icerik", w=0.2, text="Sayfada marka adı geçiyor"))
        if (P.get("has_pw") or P.get("has_card")) and (mention or sim >= 0.25 or la):
            what = "şifre" if P.get("has_pw") else "kart bilgisi"; ev.append(dict(cat="form", w=0.6, text=f"Resmi olmayan adreste {what} isteyen form var"))
        for f in P.get("forms", []):
            if (f.get("pw") or f.get("card")) and f.get("action_host") and reg_domain(f["action_host"]) != reg:
                ev.append(dict(cat="form", w=0.75, text=f"Form verileri başka bir alan adına gönderiliyor: {f['action_host']}")); break
        if final_reg != reg and final_reg not in offs:
            lf, whyf = lookalike(urlparse(P["final_url"]).hostname or "", officials, brand)
            ev.append(dict(cat="yonlendirme", w=0.65 if lf else 0.25, text=f"{reg} → {final_reg} yönlendirmesi" + (f"; hedef de marka taklidi görünüyor ({whyf})" if lf else "")))
        finals = {n: reg_domain(urlparse(p.get("final_url") or "").hostname or "") for n, p in obs["profiles"].items() if p.get("final_url") and not p.get("error")}
        if len(set(finals.values())) > 1:
            ev.append(dict(cat="cloaking", w=0.7, text="Ziyaretçi profiline göre farklı hedef (cloaking): " + ", ".join(f"{n}→{d}" for n, d in finals.items())))
        score = 100 * (1 - __import__("math").prod(1 - e["w"] for e in {e["cat"]: e for e in sorted(ev, key=lambda e: e["w"])}.values()))   # kategori başına en güçlü kanıt, noisy-OR
        cats = {e["cat"] for e in ev if e["w"] >= 0.3}
        if P.get("parked") and not (P.get("has_pw") or P.get("has_card")):
            ev.append(dict(cat="park", w=0.0, text="Park / satılık alan adı sayfası (içerik taklidi yok)")); return out("park", min(score, 25), "Park sayfası: marka adı içerse bile içerik taklidi yok.")
        if not ev or (not la and not mention and sim < 0.1 and "cloaking" not in cats): return out("alakasiz", min(score, 15), "Marka ile ilişkisi kanıtlanamadı.")
        if score >= 80 and len(cats) >= 3 and cats & {"icerik", "form", "cloaking"}: return out("sahte_dogrulandi", score, f"{len(cats)} bağımsız kanıt kategorisi aynı sonucu gösteriyor.")
        if score >= 50 and len(cats) >= 2: return out("supheli_yuksek", score, "Birden fazla kanıt var ama doğrulama için yeterli sayıda bağımsız kategori yok.")
        if score >= 30: return out("supheli", score, "Zayıf/tek kategorili kanıt: kesin hüküm verilmedi, elle kontrol önerilir.")
        return out("dusuk_risk", score, "Güçlü kanıt yok.")

    # ----- izleme
    def add_watch(self, url, brand, officials, every_min=360):
        url = url if "://" in url else "http://" + url
        self.q("INSERT INTO watch(url,brand,officials,every_min,next_run,active) VALUES(?,?,?,?,?,1) ON CONFLICT(url) DO UPDATE SET brand=?,officials=?,every_min=?,active=1,next_run=?",
               (url, brand, json.dumps(list(officials)), every_min, time.time(), brand, json.dumps(list(officials)), every_min, time.time()), write=True)
        return url

    def list_watch(self):
        return [dict(id=r[0], url=r[1], brand=r[2], every_min=r[3], next_run=r[4], last=self.last_finding(r[1])) for r in self.q("SELECT id,url,brand,every_min,next_run FROM watch WHERE active=1")]

    def remove_watch(self, wid): self.q("UPDATE watch SET active=0 WHERE id=?", (wid,), write=True)

    def last_finding(self, url, n=1):
        rows = self.q("SELECT id,ts,verdict,score,obs_id FROM finding WHERE url=? ORDER BY id DESC LIMIT ?", (url, n))
        return [dict(id=r[0], ts=r[1], verdict=r[2], label=VERDICT_TR.get(r[2], r[2]), score=r[3], obs_id=r[4]) for r in rows] if n > 1 else (dict(id=rows[0][0], ts=rows[0][1], verdict=rows[0][2], label=VERDICT_TR.get(rows[0][2], rows[0][2]), score=rows[0][3], obs_id=rows[0][4]) if rows else None)

    def obs(self, oid):
        r = self.q("SELECT data FROM obs WHERE id=?", (oid,), one=True); return json.loads(r[0]) if r else None

    def alert(self, url, sev, msg): self.q("INSERT INTO alert(ts,url,sev,msg) VALUES(?,?,?,?)", (time.time(), url, sev, msg), write=True)

    def alerts(self, unread=False):
        return [dict(id=r[0], ts=r[1], url=r[2], sev=r[3], msg=r[4], read=r[5]) for r in self.q("SELECT id,ts,url,sev,msg,read FROM alert " + ("WHERE read=0 " if unread else "") + "ORDER BY id DESC LIMIT 100")]

    def mark_read(self): self.q("UPDATE alert SET read=1", write=True)

    def run_watch(self, w):
        prev = self.last_finding(w["url"]); prev_obs = self.obs(prev["obs_id"]) if prev else None
        res = self.investigate(w["url"], w["brand"], json.loads(w["officials"]) if isinstance(w["officials"], str) else w["officials"])
        ch = []
        if prev and prev["verdict"] != res["verdict"]: ch.append(f"Karar değişti: {prev['label']} → {res['label']}")
        if prev_obs:
            a, b = prev_obs["profiles"].get(prev_obs["primary"], {}), res["obs"]["profiles"].get(res["obs"]["primary"], {})
            if a.get("final_url") != b.get("final_url") and b.get("final_url"): ch.append(f"Yönlendirme hedefi değişti: {a.get('final_url') or '-'} → {b.get('final_url')}")
            if a.get("text_hash") and b.get("text_hash") and a["text_hash"] != b["text_hash"]: ch.append("Sayfa içeriği değişti")
            if b.get("has_pw") and not a.get("has_pw"): ch.append("Sayfaya şifre formu eklendi")
            if a.get("error") and not b.get("error"): ch.append("Sayfa yeniden erişilebilir oldu")
        elif not prev: ch.append(f"İlk tarama: {res['label']} (skor {res['score']})")
        if ch: self.alert(w["url"], "kritik" if res["verdict"] in ("sahte_dogrulandi", "supheli_yuksek") else "bilgi", " | ".join(ch))
        return res, ch

    def run_due(self):
        n = 0
        for r in self.q("SELECT id,url,brand,officials,every_min FROM watch WHERE active=1 AND next_run<=?", (time.time(),)):
            self.q("UPDATE watch SET next_run=? WHERE id=?", (time.time() + r[4] * 60, r[0]), write=True)
            try: self.run_watch(dict(id=r[0], url=r[1], brand=r[2], officials=r[3])); n += 1
            except Exception as e: self.alert(r[1], "bilgi", f"İzleme hatası: {type(e).__name__}: {e}")
        return n

    def start_scheduler(self, every=60):
        def loop():
            while True:
                try: self.run_due()
                except Exception: pass
                time.sleep(every)
        threading.Thread(target=loop, daemon=True).start()

    def report(self, url):
        rows = self.last_finding(url, 5)
        if not rows: return "Bu adres için kayıt yok."
        r = rows[0]; obs = self.obs(r["obs_id"]); ev = json.loads(self.q("SELECT reasons FROM finding WHERE id=?", (r["id"],), one=True)[0])
        P = obs["profiles"].get(obs["primary"], {})
        md = [f"# Kanıt raporu: {url}", f"- Tarama zamanı: {obs['ts']}", f"- Karar: **{r['label']}** (skor {r['score']}/100)", f"- Birincil profil: {obs['primary']}", ""]
        md += ["## Kanıtlar (bağımsız kategoriler)"] + ([f"- [{e['cat']}] ağırlık {e['w']}: {e['text']}" for e in ev] or ["- Kanıt bulunamadı."])
        md += ["", "## Yönlendirme zinciri"] + [f"{i}. `{c['how']}` {c['url']}" for i, c in enumerate(P.get("chain", []), 1)]
        md += ["", f"## Sayfa\n- Başlık: {P.get('title') or '-'}\n- Şifre formu: {'evet' if P.get('has_pw') else 'hayır'} | Kart alanı: {'evet' if P.get('has_card') else 'hayır'}"]
        for n, p in obs["profiles"].items():
            md.append(f"- Profil `{n}`: son adres {p.get('final_url') or '-'}" + (f" | ekran görüntüsü: {p['shot']} (sha256 {p['shot_sha256'][:16]}…)" if p.get("shot") else "") + (f" | hata: {p['error']}" if p.get("error") else ""))
        if len(rows) > 1: md += ["", "## Geçmiş"] + [f"- {datetime.fromtimestamp(x['ts']).strftime('%d.%m.%Y %H:%M')}: {x['label']} ({x['score']})" for x in rows]
        md += ["", "> Bu rapor otomatik analizdir; hukuki/şikâyet süreçlerinde kanıtları elle doğrulayın."]
        return "\n".join(md)
