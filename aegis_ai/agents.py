#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""aegis_agents.py - AegisWatch uzman ajanları. Her ajan bağımsız bir fonksiyondur; ortak arayüz: fn(args, env) -> {"text", "data"}.
Orkestratör (Malt AI) ajanları araç olarak çağırır; her ajan tek başına da test edilebilir (bkz. tests/)."""
import json, os, re, socket, time, unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

import aegis_core as ac

REGISTRY = {}
TLD_SWAP = ["com", "net", "org", "co", "info", "xyz", "online", "site", "shop", "top", "app", "io", "com.tr", "net.tr", "tr", "cc", "vip", "club"]
SUSP_TLD = {"xyz", "top", "icu", "cfd", "sbs", "bond", "cyou", "click", "link", "vip", "rest", "fun", "buzz", "monster", "ws", "cc", "pw"}
URGENCY = re.compile(r"(hesabınız(ı)? (askıya|kapatıl|bloke|doğrulay)|hemen (giriş|doğrula)|son \d+ (saat|gün)|işlem(iniz)? (iptal|durdur)|güvenlik (uyarısı|doğrulaması)|"
                     r"verify your account|account (suspended|locked|limited)|urgent action|confirm your identity)", re.I)
CYR = {"а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y", "і": "i", "ј": "j", "ѕ": "s", "һ": "h", "ԁ": "d", "ԛ": "q", "ɡ": "g",
       "ο": "o", "α": "a", "ε": "e", "ν": "v", "ρ": "p", "τ": "t", "ι": "i", "κ": "k", "ı": "i"}


def agent(name, title, desc, params, critical=False, web=True):
    def deco(fn):
        REGISTRY[name] = dict(name=name, title=title, desc=desc, params=params, critical=critical, web=web, fn=fn)
        return fn
    return deco


def tool_specs(web=True):
    return [dict(name=a["name"], description=f"[{a['title']}] {a['desc']}", parameters={"type": "object", "properties": a["params"], "required": list(a["params"])[:1] if a["name"] not in ("typosquat_adaylari", "rapor_olustur_yok") else []})
            for a in REGISTRY.values() if web or not a["web"]]


def call(name, args, env):
    a = REGISTRY.get(name)
    if not a: return dict(text=f"Bilinmeyen ajan: {name}", data={})
    try: return a["fn"](args or {}, env)
    except Exception as e: return dict(text=f"Ajan hatası ({name}): {type(e).__name__}: {e}", data={"hata": str(e)})


# ------------------------------------------------------------------ ortam (test için enjekte edilebilir ağ fonksiyonları)
def _json(url, timeout=12):
    try:
        with urlopen(Request(url, headers={"User-Agent": "AegisWatch/1.0"}), timeout=timeout) as r: return json.loads(r.read(6_000_000).decode("utf-8", "replace"))
    except Exception: return None


def _text(url, timeout=15):
    try:
        with urlopen(Request(url, headers={"User-Agent": "AegisWatch/1.0"}), timeout=timeout) as r: return r.read(8_000_000).decode("utf-8", "replace")
    except Exception: return None


def _resolve(host):
    try: return sorted({i[4][0].split("%")[0] for i in socket.getaddrinfo(host, None)})
    except Exception: return []


def make_env(core, brand="", officials=(), web=True, emit=None, **over):
    env = dict(core=core, brand=brand, officials=[o for o in officials if o], web=web, emit=emit or (lambda e: None), http_json=_json, http_text=_text, resolve=_resolve, cache={})
    env.update(over); return env


def _host(x): p = urlparse(x if "://" in x else "//" + x); return (p.hostname or "").lower()
def _url(x): return x if "://" in x else "http://" + x
def _need(args, key): v = str(args.get(key, "")).strip(); return v or None


def slim(r):
    P = r["obs"]["profiles"].get(r["obs"]["primary"], {})
    return dict(url=r["url"], verdict=r["verdict"], label=r["label"], score=r["score"], confidence=r["confidence"], confidence_label=r["confidence_label"], categories=r["categories"],
                contradictions=r["contradictions"], summary=r["summary"], evidence=r["evidence"], finding_id=r["finding_id"], ts=r["obs"]["ts"], title=P.get("title", ""),
                chain=[f"{c['how']}: {c['url']}" for c in P.get("chain", [])], final_url=P.get("final_url", ""),
                profiles={n: dict(final_url=p.get("final_url", ""), shot=p.get("shot", ""), error=p.get("error", "")) for n, p in r["obs"]["profiles"].items()})


# ------------------------------------------------------------------ 1. Domain Intelligence
@agent("alan_adi_istihbarati", "Domain Intelligence Agent", "Alan adının DNS/IP bilgisini ve RDAP ile kayıt yaşını/kuruluşunu verir. Yaş bilinmiyorsa 'yeni' varsayılmaz.",
       {"alan_adi": {"type": "string", "description": "örn. ornek-giris.xyz"}})
def a_domain(args, env):
    d = _need(args, "alan_adi") and _host(args["alan_adi"])
    if not d: return dict(text="alan_adi gerekli.", data={})
    ips, reg = env["resolve"](d), ac.reg_domain(d)
    rd = env["http_json"](f"https://rdap.org/domain/{quote(reg)}"); created = age = registrar = None
    if isinstance(rd, dict):
        for e in rd.get("events", []):
            if e.get("eventAction") == "registration": created = e.get("eventDate")
        if created:
            try: age = (datetime.now(timezone.utc) - datetime.fromisoformat(created.replace("Z", "+00:00"))).days
            except ValueError: age = None
        for ent in rd.get("entities", []):
            if "registrar" in ent.get("roles", []):
                try: registrar = next(x[3] for x in ent["vcardArray"][1] if x[0] == "fn")
                except Exception: pass
    data = dict(alan_adi=d, kayitli_domain=reg, ip_adresleri=ips, dns_cozuluyor=bool(ips), rdap_ulasildi=isinstance(rd, dict), kayit_tarihi=created, yas_gun=age, kayit_kurulusu=registrar, evidence=[])
    if age is not None and age < 30: data["evidence"].append(dict(cat="altyapi", w=0.3, text=f"Alan adı yalnızca {age} gün önce kaydedilmiş", src=f"rdap:{reg}", kind="RDAP"))
    txt = [f"Alan adı: {d} (kayıtlı: {reg})", f"DNS: {', '.join(ips) if ips else 'çözülmüyor'}"]
    txt.append(f"Kayıt tarihi: {created} ({age} gün) | Kuruluş: {registrar or '?'}" if age is not None else "RDAP: yaş bilgisine ulaşılamadı (yeni olduğu varsayılmaz).")
    return dict(text="\n".join(txt), data=data)


# ------------------------------------------------------------------ 2. Typosquatting
def variants(label):
    out = {}
    def add(v, k):
        if v and v != label and v not in out: out[v] = k
    for i in range(len(label)): add(label[:i] + label[i + 1:], "harf atlama")
    for i in range(len(label) - 1): add(label[:i] + label[i + 1] + label[i] + label[i + 2:], "harf yer değiştirme")
    for i in range(len(label)): add(label[:i] + label[i] * 2 + label[i + 1:], "harf tekrarı")
    hg = {"o": "0", "l": "1", "i": "1", "e": "3", "a": "4", "s": "5", "m": "rn", "w": "vv"}
    for i, ch in enumerate(label):
        if ch in hg: add(label[:i] + hg[ch] + label[i + 1:], "karakter taklidi")
    for i in range(2, len(label) - 1): add(label[:i] + "-" + label[i:], "tire ekleme")
    for kw in ("giris", "login", "destek", "resmi", "online", "guvenli", "kampanya", "mobil"):
        add(label + kw, "anahtar kelime"); add(label + "-" + kw, "anahtar kelime")
    return out


@agent("typosquat_adaylari", "Typosquatting Detection Agent", "Resmi alan adının yazım hatası/taklit varyasyonlarını üretir ve DNS'te kayıtlı olanları bulur.",
       {"alan_adi": {"type": "string", "description": "Resmi alan adı (boşsa profildeki ilk resmi domain)"}, "dns_kontrol": {"type": "boolean"}, "limit": {"type": "integer"}})
def a_typo(args, env):
    base = _host(args.get("alan_adi") or (env["officials"][0] if env["officials"] else ""))
    if not base: return dict(text="Resmi alan adı verilmedi.", data={})
    reg = ac.reg_domain(base); label, tld = reg.split(".", 1)
    cands = {}
    for v, k in variants(label).items(): cands[f"{v}.{tld}"] = k
    for t in TLD_SWAP:
        if t != tld: cands[f"{label}.{t}"] = "uzantı değişimi"
    items = list(cands.items())[:600]; limit = int(args.get("limit") or 40)
    found = []
    if args.get("dns_kontrol", True):
        with ThreadPoolExecutor(32) as ex:
            for (d, k), ips in zip(items, ex.map(lambda it: env["resolve"](it[0]), items)):
                if ips: found.append(dict(alan_adi=d, teknik=k, ip=ips[:2]))
    data = dict(taban=reg, uretilen=len(items), dns_kayitli=found[:limit], dns_kayitli_sayisi=len(found), ornek_adaylar=[d for d, _ in items[:15]])
    t = f"{reg} için {len(items)} varyasyon üretildi; DNS'te kayıtlı: {len(found)}.\n" + "\n".join(f"- {f['alan_adi']} ({f['teknik']}) {f['ip']}" for f in found[:limit])
    return dict(text=t, data=data)


# ------------------------------------------------------------------ 3. Homoglyph & IDN
@agent("homoglif_idn_analizi", "Homoglyph & IDN Analysis Agent", "Alan adındaki punycode/IDN, karışık yazı sistemi ve resmi adrese görsel benzerlik (homoglif) analizi.",
       {"alan_adi": {"type": "string"}})
def a_homoglyph(args, env):
    d = _host(args.get("alan_adi", ""))
    if not d: return dict(text="alan_adi gerekli.", data={})
    try: uni = ".".join(l.encode("ascii").decode("idna") if l.startswith("xn--") else l for l in d.split("."))
    except UnicodeError: uni = d
    letters = [c for c in uni.split(".")[0] if c.isalpha()]
    scripts = sorted({unicodedata.name(c, "?").split()[0] for c in letters})
    conf = [f"{c}→{CYR[c]}" for c in letters if c in CYR]
    mapped = "".join(CYR.get(c, c) for c in uni.split(".")[0])
    off_labels = {ac.skeleton(ac.reg_domain(_host(o)).split(".")[0]) for o in env["officials"]}
    match = ac.skeleton(mapped) in off_labels and uni.split(".")[0] not in {ac.reg_domain(_host(o)).split(".")[0] for o in env["officials"]}
    data = dict(alan_adi=d, unicode_hali=uni, punycode=d.startswith("xn--") or ".xn--" in d, yazi_sistemleri=scripts, karisik_yazi=len(scripts) > 1, benzer_karakterler=conf, resmi_adrese_gorsel_esdeger=match, evidence=[])
    if match: data["evidence"].append(dict(cat="alan_adi", w=0.85, text=f"«{uni}» resmi adresle görsel olarak aynı (karakter taklidi: {', '.join(conf) or 'rakam/harf benzerliği'})", src=f"dns:{d}", kind="homoglif analizi"))
    elif len(scripts) > 1: data["evidence"].append(dict(cat="alan_adi", w=0.5, text=f"Karışık yazı sistemi: {', '.join(scripts)}", src=f"dns:{d}", kind="IDN analizi"))
    return dict(text=f"Unicode: {uni} | Yazı sistemleri: {scripts} | Benzer karakterler: {conf or '-'} | Resmi adresle görsel eş değer: {'EVET' if match else 'hayır'}", data=data)


# ------------------------------------------------------------------ 4. Redirect chain
@agent("yonlendirme_zinciri", "Redirect Chain Analysis Agent", "Adresin yönlendirme zincirini (HTTP/meta/JS) ve — tarayıcı varsa — ziyaretçi profiline göre farklı hedefe gidip gitmediğini (cloaking) inceler.",
       {"url": {"type": "string"}, "cloaking_testi": {"type": "boolean"}})
def a_redirect(args, env):
    url = _url(str(args.get("url", "")))
    chain, html, st, err = ac.trace(url)
    data = dict(url=url, zincir=[f"{c['how']}: {c['url']}" for c in chain], son_adres=chain[-1]["url"] if chain else url, http_durum=st, hata=err, profiller={})
    if args.get("cloaking_testi", True):
        if ac.browser_available():
            for n, p in ac.browser_visit(url, ["masaustu", "mobil_google"], env["core"].shots).items(): data["profiller"][n] = p.get("final_url") or p.get("error")
            finals = {ac.site_key(v) for v in data["profiller"].values() if v and "://" in v}
            data["cloaking"] = len(finals) > 1
        else: data["cloaking"] = None; data["not"] = "Cloaking testi yapılamadı: tarayıcı (Playwright) kurulu değil."
    t = f"Zincir ({len(chain)} adım):\n" + "\n".join(data["zincir"]) + f"\nSon adres: {data['son_adres']}" + (f"\nHata: {err}" if err else "")
    if data["profiller"]: t += "\nProfil sonuçları: " + json.dumps(data["profiller"], ensure_ascii=False) + f"\nCloaking: {'EVET' if data.get('cloaking') else 'hayır'}"
    elif data.get("not"): t += "\n" + data["not"]
    return dict(text=t, data=data)


# ------------------------------------------------------------------ 5. Web Content
@agent("icerik_analizi", "Web Content Analysis Agent", "Sayfanın başlık, metin, form ve dış bağlantılarını çıkarır (yeni URL keşfi için). render=true ise JavaScript'i gerçek tarayıcıda çalıştırır.",
       {"url": {"type": "string"}, "render": {"type": "boolean"}})
def a_content(args, env):
    url = _url(str(args.get("url", "")))
    if args.get("render") and ac.browser_available():
        p = ac.browser_visit(url, ["masaustu"], env["core"].shots)["masaustu"]; mode = "tarayıcı (JS çalıştırıldı)"
        if p.get("error"): return dict(text=f"Sayfa açılamadı: {p['error']}", data=p)
    else:
        chain, html, st, err = ac.trace(url)
        if not html: return dict(text=f"Sayfa alınamadı: {err or st}", data=dict(hata=err))
        p = ac.summarize_page(html, chain[-1]["url"]); p["final_url"] = chain[-1]["url"]; mode = "HTTP (JS çalıştırılmadı)"
    clean, n_inj = ac.sanitize(p.get("text", ""))
    data = dict(url=url, mod=mode, son_adres=p.get("final_url"), baslik=p.get("title"), sifre_formu=p.get("has_pw"), kart_alani=p.get("has_card"), park_sayfasi=p.get("parked"),
                formlar=[{k: f.get(k) for k in ("action_host", "method", "pw", "card")} for f in p.get("forms", [])], dis_baglantilar=p.get("ext_links", [])[:20], ai_talimati_sayisi=n_inj,
                metin_ozeti=clean[:1200])
    return dict(text=f"[{mode}] Başlık: {data['baslik']}\nŞifre formu: {data['sifre_formu']} | Kart alanı: {data['kart_alani']} | Park: {data['park_sayfasi']}\n"
                     f"Dış bağlantılar (keşif için): {data['dis_baglantilar'][:8]}\nYapay zekâya yönelik talimat benzeri metin: {n_inj}\nMetin özeti: {clean[:600]}", data=data)


# ------------------------------------------------------------------ 6. Brand Impersonation
@agent("marka_taklidi_analizi", "Brand Impersonation Detection Agent", "Adresin alan adı ve içerik olarak resmi markayı taklit edip etmediğini ölçer (alan adı benzerliği + içerik benzerliği).",
       {"url": {"type": "string"}})
def a_brand(args, env):
    url = _url(str(args.get("url", ""))); core = env["core"]
    la, why = ac.lookalike(_host(url), env["officials"], env["brand"])
    chain, html, st, err = ac.trace(url); sim = 0.0; mention = False
    if html:
        p = ac.summarize_page(html, chain[-1]["url"]); sim = ac.jaccard(p["text"], core.baseline(env["officials"])) if env["officials"] else 0.0
        mention = bool(env["brand"]) and ac.skeleton(env["brand"]) in ac.skeleton(p["title"] + " " + p["text"][:3000])
    data = dict(alan_adi_benzerlik=la, alan_adi_aciklama=why, icerik_benzerligi=round(sim, 3), markadi_geciyor=mention, hata=err, evidence=[])
    if la: data["evidence"].append(dict(cat="alan_adi", w=round(la * 0.6, 2), text=why, src=url, kind="alan adı analizi"))
    if sim >= 0.25: data["evidence"].append(dict(cat="icerik", w=0.75 if sim >= 0.5 else 0.45, text=f"İçerik resmi siteyle %{int(sim * 100)} benzer", src=url, kind="içerik karşılaştırma"))
    return dict(text=f"Alan adı benzerliği: {la:.2f} {why}\nİçerik benzerliği: %{int(sim * 100)} | Sayfada marka adı: {mention}" + (f"\nHata: {err}" if err else ""), data=data)


# ------------------------------------------------------------------ 7. Phishing
@agent("oltalama_gostergeleri", "Phishing Detection Agent", "Kimlik/kart formu, forma gönderilen farklı alan adı, aciliyet dili ve şüpheli alan adı özellikleri gibi oltalama GÖSTERGELERİNİ listeler (kesin hüküm vermez).",
       {"url": {"type": "string"}})
def a_phish(args, env):
    url = _url(str(args.get("url", ""))); host = _host(url); ind = []
    chain, html, st, err = ac.trace(url)
    tld = host.rsplit(".", 1)[-1] if "." in host else ""
    if tld in SUSP_TLD: ind.append(f"Sık kötüye kullanılan uzantı: .{tld}")
    if re.fullmatch(r"[\d.]+", host): ind.append("Adres bir IP")
    if host.count(".") >= 4: ind.append("Çok katmanlı alt alan adı")
    if host.count("-") >= 3: ind.append("Çok sayıda tire")
    if "xn--" in host: ind.append("Punycode/IDN alan adı")
    if "@" in url: ind.append("Adreste '@' karakteri")
    if html:
        p = ac.summarize_page(html, chain[-1]["url"]); body = p["title"] + " " + p["text"]
        if p["has_pw"]: ind.append("Şifre alanı var")
        if p["has_card"]: ind.append("Kart/IBAN alanı var")
        for f in p["forms"]:
            if (f["pw"] or f["card"]) and f["action_host"] and ac.reg_domain(f["action_host"]) != ac.reg_domain(host): ind.append(f"Form verisi başka alan adına gidiyor: {f['action_host']}")
        if URGENCY.search(body): ind.append("Aciliyet/tehdit dili")
        if ac.sanitize(body)[1]: ind.append("Sayfa yapay zekâ araçlarına talimat veriyor (manipülasyon girişimi)")
    data = dict(url=url, gostergeler=ind, sayi=len(ind), hata=err)
    return dict(text=f"{len(ind)} oltalama göstergesi (kesin hüküm değildir):\n" + "\n".join(f"- {i}" for i in ind) if ind else "Belirgin oltalama göstergesi bulunamadı." + (f" (Hata: {err})" if err else ""), data=data)


# ------------------------------------------------------------------ 8. Visual Similarity
def dhash(path, size=16):
    from PIL import Image
    im = Image.open(path).convert("L").resize((size + 1, size)); px = list(im.getdata()); bits = 0
    for r in range(size):
        for c in range(size): bits = (bits << 1) | (px[r * (size + 1) + c] > px[r * (size + 1) + c + 1])
    return bits


@agent("gorsel_benzerlik", "Visual Similarity Analysis Agent", "Adresin ve resmi sitenin ekran görüntülerini gerçek tarayıcıda alıp algısal özet (dHash) ile görsel benzerliği ölçer.",
       {"url": {"type": "string"}, "resmi_url": {"type": "string", "description": "boşsa profildeki ilk resmi domain"}})
def a_visual(args, env):
    try: import PIL  # noqa
    except ImportError: return dict(text="Görsel benzerlik için Pillow gerekli: pip install pillow", data={"hata": "pillow yok"})
    if not ac.browser_available(): return dict(text="Görsel benzerlik için tarayıcı gerekli: pip install playwright && playwright install chromium", data={"hata": "playwright yok"})
    url = _url(str(args.get("url", ""))); off = args.get("resmi_url") or (env["officials"][0] if env["officials"] else "")
    if not off: return dict(text="Resmi adres verilmedi.", data={})
    a = ac.browser_visit(url, ["masaustu"], env["core"].shots)["masaustu"]; b = ac.browser_visit(_url(off), ["masaustu"], env["core"].shots)["masaustu"]
    if a.get("error") or b.get("error"): return dict(text=f"Ekran görüntüsü alınamadı: {a.get('error') or b.get('error')}", data={})
    ha, hb = dhash(os.path.join(env["core"].shots, a["shot"])), dhash(os.path.join(env["core"].shots, b["shot"]))
    sim = 1 - bin(ha ^ hb).count("1") / 256
    data = dict(url=url, resmi=off, gorsel_benzerlik=round(sim, 3), ekran_goruntusu=a["shot"], resmi_ekran_goruntusu=b["shot"], evidence=[])
    if sim >= 0.9: data["evidence"].append(dict(cat="gorsel", w=0.6, text=f"Ekran görüntüsü resmi siteyle %{int(sim * 100)} aynı", src=url, kind="görsel karşılaştırma (dHash)"))
    elif sim >= 0.8: data["evidence"].append(dict(cat="gorsel", w=0.35, text=f"Ekran görüntüsü resmi siteye %{int(sim * 100)} benziyor", src=url, kind="görsel karşılaştırma (dHash)"))
    return dict(text=f"Görsel benzerlik: %{int(sim * 100)} (dHash, ilk ekran). Dosyalar: {a['shot']} / {b['shot']}", data=data)


# ------------------------------------------------------------------ 9. Threat Intelligence
@agent("tehdit_istihbarati", "Threat Intelligence Agent", "OpenPhish akışında listeli mi ve sertifika şeffaflığı (crt.sh) kayıtlarında ne zaman görüldü? Kaynağa ulaşılamazsa 'temiz' DENMEZ.",
       {"url": {"type": "string", "description": "URL veya alan adı"}})
def a_intel(args, env):
    host = _host(str(args.get("url", ""))); reg = ac.reg_domain(host)
    if not host: return dict(text="url gerekli.", data={})
    c = env["cache"]
    if "feed" not in c or time.time() - c["feed"][0] > 3600: c["feed"] = (time.time(), env["http_text"]("https://openphish.com/feed.txt"))
    feed = c["feed"][1]
    listed = [u for u in (feed or "").splitlines() if host in (urlparse(u.strip()).hostname or "").lower()][:3] if feed else []
    ct = env["http_json"](f"https://crt.sh/?q={quote(reg)}&output=json"); first = None; n = None
    if isinstance(ct, list) and ct:
        n = len(ct); first = min((x.get("not_before") for x in ct if x.get("not_before")), default=None)
    data = dict(alan_adi=host, openphish=("ulasildi" if feed else "ulasilamadi"), listede=bool(listed), listelenen=listed, crt_sh=("ulasildi" if isinstance(ct, list) else "ulasilamadi"), sertifika_sayisi=n, ilk_sertifika=first, evidence=[])
    if listed: data["evidence"].append(dict(cat="tehdit_istihbarati", w=0.7, text=f"OpenPhish akışında listeli: {listed[0]}", src="https://openphish.com/feed.txt", kind="tehdit akışı"))
    t = (f"OpenPhish: {'LİSTEDE ' + listed[0] if listed else ('listede değil' if feed else 'kaynağa ulaşılamadı (sonuç yok, temiz anlamına gelmez)')}\n"
         f"crt.sh: {str(n) + ' sertifika, ilk görülme ' + str(first) if n else ('kayıt yok' if isinstance(ct, list) else 'kaynağa ulaşılamadı')}")
    return dict(text=t, data=data)


# ------------------------------------------------------------------ 10. Evidence Verification + Risk Assessment
@agent("kanit_ve_risk_degerlendirmesi", "Evidence Verification & Risk Assessment Agent",
       "Adresi gerçek tarayıcıyla (masaüstü + mobil/Google yönlendirmeli) ziyaret edip kanıt toplar, bağımsız kanıt kategorilerine göre risk ve güven düzeyi hesaplar, kanıtı arşivler. Tek bulguyla 'sahte' hükmü vermez.",
       {"url": {"type": "string"}, "tarayici": {"type": "boolean"}})
def a_risk(args, env):
    url = _url(str(args.get("url", ""))); extra = []
    for name in ("tehdit_istihbarati", "alan_adi_istihbarati"):
        if env["web"]:
            r = REGISTRY[name]["fn"]({"url": url, "alan_adi": url}, env); extra += r["data"].get("evidence", [])
    res = env["core"].investigate(url, env["brand"], env["officials"], use_browser=args.get("tarayici", True), extra=extra)
    f = slim(res); env["emit"]({"t": "finding", "finding": f})
    lines = [f"KARAR: {f['label']} | skor {f['score']}/100 | güven: {f['confidence_label']} ({f['confidence']}) | bağımsız kategori: {len(f['categories'])} {f['categories']}", f"Gerekçe: {f['summary']}"]
    lines += [f"- [{e['cat']}] {e['text']} (kaynak: {e['src']}, tür: {e['kind']})" for e in f["evidence"]] or ["- Kanıt yok"]
    if f["contradictions"]: lines += ["ÇELİŞKİLER:"] + [f"! {c}" for c in f["contradictions"]]
    lines.append("Not: karar yalnızca otomatik kanıtlara dayanır; kesin hüküm vermeden önce elle doğrulayın.")
    return dict(text="\n".join(lines), data=f)


@agent("rapor_olustur", "Report Generation Agent", "Bir adres için kanıtları, zinciri, ekran görüntüsü özetini ve geçmişi içeren Markdown raporu üretir.", {"url": {"type": "string"}})
def a_report(args, env): return dict(text=env["core"].report(_url(str(args.get("url", "")))), data={})


# ------------------------------------------------------------------ izleme (otomatik takip)
@agent("izleme_ekle", "Monitoring Agent", "Adresi periyodik izlemeye alır; içerik/yönlendirme/karar değişince uyarı üretir. KRİTİK: kullanıcı onayı ister.",
       {"url": {"type": "string"}, "aralik_dk": {"type": "integer", "description": "varsayılan 360"}}, critical=True)
def a_watch_add(args, env):
    u = env["core"].add_watch(_url(str(args.get("url", ""))), env["brand"], env["officials"], int(args.get("aralik_dk") or 360)); return dict(text=f"İzlemeye alındı: {u}", data=dict(url=u))


@agent("izleme_durumu", "Monitoring Agent", "İzlenen adresleri ve son kararlarını listeler.", {}, web=False)
def a_watch_list(args, env):
    w = env["core"].list_watch(); return dict(text="\n".join(f"#{x['id']} {x['url']} (her {x['every_min']} dk) son: {(x['last'] or {}).get('label', '-')}" for x in w) or "İzleme listesi boş.", data=dict(izlenen=w))


@agent("izleme_sil", "Monitoring Agent", "İzlemeyi kaldırır. KRİTİK: kullanıcı onayı ister.", {"id": {"type": "integer"}}, critical=True, web=False)
def a_watch_del(args, env): env["core"].remove_watch(int(args.get("id", 0))); return dict(text="İzleme kaldırıldı.", data={})
