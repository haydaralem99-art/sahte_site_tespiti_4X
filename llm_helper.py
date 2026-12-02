"""AegisWatch opsiyonel Yapay Zeka (Mistral / Gemini / Groq / OpenAI) katmanı."""
import json
import os
import re
from urllib.request import Request, urlopen

UA = "AegisWatch-AI/2.3"


def _post_json(url, payload, headers=None, timeout=18):
    try:
        req = Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": UA, **(headers or {})},
            method="POST",
        )
        with urlopen(req, timeout=timeout) as r:
            return json.loads(r.read(2_500_000).decode("utf-8", "replace"))
    except Exception:
        return None


def _extract_json_block(text):
    if not text:
        return None
    s = str(text).strip()
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", s, re.I)
    if m:
        s = m.group(1).strip()
    for opener, closer in (("{", "}"), ("[", "]")):
        i, j = s.find(opener), s.rfind(closer)
        if i != -1 and j > i:
            try:
                return json.loads(s[i:j + 1])
            except Exception:
                continue
    return None


def active_ai_providers():
    out = []
    if os.environ.get("MISTRAL_API_KEY", "").strip():
        out.append("Mistral")
    if os.environ.get("GEMINI_API_KEY", "").strip():
        out.append("Gemini")
    if os.environ.get("GROQ_API_KEY", "").strip():
        out.append("Groq")
    if os.environ.get("OPENAI_API_KEY", "").strip():
        out.append("OpenAI")
    return out


def _call_mistral(prompt, system_prompt, timeout=18):
    key = os.environ.get("MISTRAL_API_KEY", "").strip()
    if not key:
        return ""
    model = os.environ.get("MISTRAL_MODEL", "mistral-small-latest").strip() or "mistral-small-latest"
    data = _post_json(
        "https://api.mistral.ai/v1/chat/completions",
        {
            "model": model,
            "temperature": 0.2,
            "max_tokens": 900,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
        },
        headers={"Authorization": f"Bearer {key}"},
        timeout=timeout,
    )
    choices = (data or {}).get("choices") or []
    if choices:
        return (((choices[0] or {}).get("message") or {}).get("content") or "").strip()
    return ""


def _call_gemini(prompt, system_prompt, timeout=18):
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        return ""
    model = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
    data = _post_json(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}",
        {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2, "maxOutputTokens": 900},
        },
        timeout=timeout,
    )
    cands = (data or {}).get("candidates") or []
    if cands:
        parts = (((cands[0] or {}).get("content") or {}).get("parts") or [])
        return "".join(str(p.get("text", "")) for p in parts).strip()
    return ""


def _call_openai_compat(base_url, env_key, default_model, prompt, system_prompt, timeout=18):
    key = os.environ.get(env_key, "").strip()
    if not key:
        return ""
    data = _post_json(
        base_url,
        {
            "model": default_model,
            "temperature": 0.2,
            "max_tokens": 900,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
        },
        headers={"Authorization": f"Bearer {key}"},
        timeout=timeout,
    )
    choices = (data or {}).get("choices") or []
    if choices:
        return (((choices[0] or {}).get("message") or {}).get("content") or "").strip()
    return ""


def ask_ai(prompt, system_prompt="Sen siber güvenlik ve marka taklidi istihbaratı uzmanısın. Yalnızca istenen JSON formatında yanıt ver."):
    for provider, fn in (
        ("Mistral", lambda: _call_mistral(prompt, system_prompt)),
        ("Gemini", lambda: _call_gemini(prompt, system_prompt)),
        ("Groq", lambda: _call_openai_compat("https://api.groq.com/openai/v1/chat/completions", "GROQ_API_KEY", "llama-3.3-70b-versatile", prompt, system_prompt)),
        ("OpenAI", lambda: _call_openai_compat("https://api.openai.com/v1/chat/completions", "OPENAI_API_KEY", "gpt-4o-mini", prompt, system_prompt)),
    ):
        txt = fn()
        if txt:
            return txt, provider
    return "", ""


def generate_niche_queries(brand, domain, num_hint="", sample_domains=(), depth=2):
    if not active_ai_providers():
        return [], ""
    cap = {1: 8, 2: 14, 3: 22}[max(1, min(3, int(depth)))]
    samples_txt = ", ".join(list(sample_domains)[:10]) or "yok"
    prompt = (
        f"Hedef marka kökü: {brand}\n"
        f"Orijinal domain: {domain}\n"
        f"Güncel sayısal kuşak ipucu: {num_hint or 'yok'}\n"
        f"Daha önce yakalanmış sahte örnekler: {samples_txt}\n\n"
        f"Bu hedefi taklit eden sahte siteleri, gizli yönlendirmeleri ve sahte giriş sayfalarını "
        f"Google/Bing aramalarında yakalamak için en fazla {cap} adet niş, kısa ve düşük gürültülü Türkçe arama sorgusu üret.\n"
        f"- Tek harf eksiltmeli/bozuk kök kalıplarını (ör. sekabe giriş gibi) ve güncel giriş/yeni adres tuzaklarını kullan.\n"
        f"- Yalnızca JSON dizisi döndür: [\"sorgu 1\", \"sorgu 2\"]"
    )
    raw, provider = ask_ai(prompt)
    parsed = _extract_json_block(raw)
    if not isinstance(parsed, list):
        return [], provider
    out = []
    for item in parsed:
        q = re.sub(r"\s+", " ", str(item or "").strip())
        if 3 <= len(q) <= 80:
            out.append(q)
    return list(dict.fromkeys(out))[:cap], provider


def review_threats_with_ai(brand, official_domain, search_hits, domain_results):
    if not active_ai_providers():
        return ""
    top_hits = [h for h in (search_hits or []) if h.get("status") in ("danger", "warning")][:12]
    top_doms = [r for r in (domain_results or []) if r.get("score", 0) >= 25 and not r.get("redirects_to_original")][:12]
    if not top_hits and not top_doms:
        return ""

    items = []
    for h in top_hits:
        items.append({
            "id": "hit:" + str(h.get("url", "")),
            "domain": h.get("final_domain") or h.get("domain") or "",
            "final_url": h.get("final_url") or h.get("url") or "",
            "title": h.get("page_title") or h.get("title") or "",
            "hops": h.get("hops", 0),
            "current_risk": h.get("risk", 0),
            "notes": h.get("reason", ""),
        })
    for r in top_doms:
        items.append({
            "id": "dom:" + str(r.get("domain", "")),
            "domain": r.get("domain", ""),
            "final_url": r.get("final_url") or "",
            "title": r.get("title") or "",
            "hops": 0,
            "current_risk": r.get("score", 0),
            "notes": r.get("why_text") or r.get("notes") or "",
        })

    prompt = (
        f"Marka: {brand} | Resmi Domain: {official_domain}\n"
        f"Aşağıdaki adayları oltalama (phishing), sahte kopya, sahte yönlendirme veya masum/alakasız sayfa açısından değerlendir.\n"
        f"Her kayıt için kısa Türkçe kanıt yorumu yaz ve risk düzeltme puanı (-15 ile +15 arası tamsayı) ver.\n"
        f"Yalnızca şu JSON nesnesini döndür:\n"
        f'{{"reviews": [{{"id": "...", "verdict": "sahte_kopya|sahte_yonlendirme|supheli|alakasiz", "delta": 0, "note": "kısa Türkçe gerekçe"}}]}}\n\n'
        f"Kayıtlar:\n{json.dumps(items, ensure_ascii=False)}"
    )
    raw, provider = ask_ai(prompt)
    parsed = _extract_json_block(raw)
    reviews = (parsed or {}).get("reviews") if isinstance(parsed, dict) else None
    if not isinstance(reviews, list):
        return provider

    by_id = {str(x.get("id")): x for x in reviews if isinstance(x, dict) and x.get("id")}
    for h in top_hits:
        rv = by_id.get("hit:" + str(h.get("url", "")))
        if not rv:
            continue
        delta = max(-10, min(12, int(rv.get("delta", 0) or 0)))
        note = str(rv.get("note") or "").strip()
        if note:
            h.setdefault("evidence", []).append(f"YZ ({provider}): {note}")
        if h.get("status") != "safe":
            h["risk"] = max(15, min(99, int(h.get("risk", 0) or 0) + delta))
            if h["risk"] >= 85:
                h["status"] = "danger"
    for r in top_doms:
        rv = by_id.get("dom:" + str(r.get("domain", "")))
        if not rv:
            continue
        delta = max(-10, min(15, int(rv.get("delta", 0) or 0)))
        note = str(rv.get("note") or "").strip()
        if note:
            r.setdefault("why", []).append(f"YZ ({provider}): {note}")
            r["why_text"] = "; ".join(r["why"])
        r["score"] = max(5, min(100, int(r.get("score", 0) or 0) + delta))
    return provider
