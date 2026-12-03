"""Faz 3: Sorgu genişletme, çoklu arama, URL keşfi ve güvenli sayfa inceleme."""

from html.parser import HTMLParser
import json
import os
import re
from typing import Any, Callable, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus, unquote, urljoin, urlparse
from urllib.request import Request, urlopen

from .contracts import EvidenceItem
from .security import SecurityError, SecurityGuard


class _PageInspectorParser(HTMLParser):
    def __init__(self, base_url: str):
        super().__init__()
        self.base_url = base_url
        self.in_title = False
        self.in_script_or_style = False
        self.title_parts: List[str] = []
        self.text_parts: List[str] = []
        self.links: List[str] = []
        self.form_count = 0
        self.password_input_count = 0

    def handle_starttag(self, tag: str, attrs: List[tuple]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t == "title":
            self.in_title = True
        elif t in ("script", "style"):
            self.in_script_or_style = True
        elif t == "a":
            href = attr_map.get("href", "").strip()
            if href and not href.startswith(("#", "javascript:", "mailto:", "tel:")):
                resolved = urljoin(self.base_url, href)
                if resolved not in self.links:
                    self.links.append(resolved)
        elif t == "form":
            self.form_count += 1
        elif t == "input" and attr_map.get("type", "").lower() == "password":
            self.password_input_count += 1

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "title":
            self.in_title = False
        elif t in ("script", "style"):
            self.in_script_or_style = False

    def handle_data(self, data: str) -> None:
        txt = re.sub(r"\s+", " ", data or "").strip()
        if not txt:
            return
        if self.in_title:
            self.title_parts.append(txt)
        elif not self.in_script_or_style:
            self.text_parts.append(txt)


class _DDGResultParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.results: List[Dict[str, str]] = []
        self._curr_title: Optional[str] = None
        self._curr_href: Optional[str] = None
        self._in_title_link = False
        self._in_snippet = False
        self._buf: List[str] = []

    def handle_starttag(self, tag: str, attrs: List[tuple]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        cls = attr_map.get("class", "")
        if tag.lower() == "a" and "result__a" in cls:
            href = attr_map.get("href", "").strip()
            if "uddg=" in href:
                q_part = href.split("uddg=", 1)[1].split("&", 1)[0]
                href = unquote(q_part)
            self._curr_href = href
            self._in_title_link = True
            self._buf = []
        elif tag.lower() in ("a", "div") and "result__snippet" in cls:
            self._in_snippet = True
            self._buf = []

    def handle_endtag(self, tag: str) -> None:
        if self._in_title_link and tag.lower() == "a":
            self._curr_title = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            self._in_title_link = False
            self._buf = []
        elif self._in_snippet and tag.lower() in ("a", "div"):
            snippet = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            if self._curr_href:
                self.results.append(
                    {
                        "title": self._curr_title or self._curr_href,
                        "link": self._curr_href,
                        "snippet": snippet,
                    }
                )
            self._curr_title = None
            self._curr_href = None
            self._in_snippet = False
            self._buf = []

    def handle_data(self, data: str) -> None:
        if self._in_title_link or self._in_snippet:
            self._buf.append(data)


def generate_query_variants(target: str, extra_terms: Optional[List[str]] = None) -> List[str]:
    """Hedef/marka/alan adı için çok dilli ve yazım varyasyonlu sorgular üretir."""
    clean = re.sub(r"^https?://", "", str(target or "").strip()).split("/")[0]
    root_brand = clean.split(".")[0] if "." in clean else clean
    base_terms = [clean]
    if root_brand and root_brand.lower() != clean.lower():
        base_terms.append(root_brand)

    typo_variants = {root_brand.lower()}
    if len(root_brand) >= 5:
        typo_variants.add(root_brand[:-1].lower())
        typo_variants.add((root_brand + "1").lower())

    suffixes = ["login", "giris", "hesap", "destek", "kampanya", "odeme"]
    queries: List[str] = []

    for term in base_terms:
        if term:
            queries.append(f'"{term}"')
            queries.append(f"{term} giris login")
            queries.append(f"{term} sahte klon destek")

    for v in sorted(typo_variants):
        if len(v) >= 4:
            queries.append(f"{v} {suffixes[0]} {suffixes[1]}")

    for extra in extra_terms or []:
        ex = str(extra or "").strip()
        if ex:
            queries.append(f"{clean} {ex}".strip())

    # Tekrarları sırayı koruyarak temizle
    seen = set()
    unique: List[str] = []
    for q in queries:
        k = q.lower()
        if k not in seen:
            seen.add(k)
            unique.append(q)
    return unique[:10]


class ResearchEngine:
    def __init__(
        self,
        guard: Optional[SecurityGuard] = None,
        serper_api_key: Optional[str] = None,
        http_fetcher: Optional[Callable[[str, Dict[str, str], Optional[bytes], str], tuple]] = None,
    ):
        self.guard = guard or SecurityGuard()
        self.serper_api_key = (serper_api_key or os.environ.get("SERPER_API_KEY", "")).strip()
        self._fetcher = http_fetcher or self._default_fetch

    def _default_fetch(
        self,
        url: str,
        headers: Dict[str, str],
        body: Optional[bytes] = None,
        method: str = "GET",
    ) -> tuple:
        self.guard.resolve_and_validate_url(url)
        req = Request(url, data=body, headers=headers, method=method)
        with urlopen(req, timeout=20) as resp:
            final_url = resp.geturl() or url
            if final_url != url:
                self.guard.resolve_and_validate_url(final_url)
            raw = resp.read(250_000).decode("utf-8", errors="replace")
            return raw, final_url

    def search_serper(self, query: str, num: int = 6) -> List[Dict[str, str]]:
        if not self.serper_api_key:
            return []
        payload = json.dumps({"q": query, "num": max(1, min(num, 15)), "gl": "tr", "hl": "tr"}).encode("utf-8")
        headers = {"X-API-KEY": self.serper_api_key, "Content-Type": "application/json"}
        raw, _ = self._fetcher("https://google.serper.dev/search", headers, payload, "POST")
        data = json.loads(raw)
        out: List[Dict[str, str]] = []
        for item in data.get("organic") or []:
            link = str(item.get("link") or "").strip()
            if link:
                out.append(
                    {
                        "source": "serper",
                        "title": str(item.get("title") or "").strip(),
                        "link": link,
                        "snippet": str(item.get("snippet") or "").strip(),
                    }
                )
        return out

    def search_duckduckgo_fallback(self, query: str, num: int = 6) -> List[Dict[str, str]]:
        url = f"https://html.duckduckgo.com/html/?q={quote_plus(query)}"
        headers = {"User-Agent": "Mozilla/5.0 (compatible; AegisWatchResearch/3.0)"}
        raw, _ = self._fetcher(url, headers, None, "GET")
        parser = _DDGResultParser()
        parser.feed(raw)
        out: List[Dict[str, str]] = []
        for r in parser.results[:num]:
            if r.get("link", "").startswith(("http://", "https://")):
                out.append(
                    {
                        "source": "duckduckgo_html",
                        "title": r.get("title", ""),
                        "link": r["link"],
                        "snippet": r.get("snippet", ""),
                    }
                )
        return out

    def multi_search(self, query: str, num: int = 6) -> List[Dict[str, str]]:
        """Önce Serper'ı dener; hata veya boş sonuçta ikincil arama kaynağına geçer."""
        results: List[Dict[str, str]] = []
        try:
            results = self.search_serper(query, num=num)
        except Exception as exc:
            self.guard.audit("serper_fallback_triggered", actor="research_engine", details={"query": query, "error": str(exc)})

        if not results:
            try:
                results = self.search_duckduckgo_fallback(query, num=num)
            except Exception as exc:
                self.guard.audit("search_all_sources_failed", actor="research_engine", details={"query": query, "error": str(exc)})

        deduped: List[Dict[str, str]] = []
        seen = set()
        for item in results:
            key = item["link"].lower()
            if key not in seen:
                seen.add(key)
                deduped.append(item)
        return deduped

    def inspect_url(self, url: str, follow_links: int = 2) -> Dict[str, Any]:
        """Hedef URL'yi ve sınırlı sayıda alt bağlantıyı güvenli şekilde inceler."""
        headers = {"User-Agent": "Mozilla/5.0 (compatible; AegisWatchInspector/3.0)"}
        html_text, final_url = self._fetcher(url, headers, None, "GET")
        parser = _PageInspectorParser(final_url)
        parser.feed(html_text)

        title = " ".join(parser.title_parts).strip()
        body_excerpt = " ".join(parser.text_parts)[:2500]
        sanitized_excerpt = self.guard.sanitize_untrusted_text(body_excerpt, source_label=final_url)

        followed: List[Dict[str, Any]] = []
        target_host = (urlparse(final_url).hostname or "").lower()
        for child_url in parser.links[: max(0, follow_links)]:
            try:
                child_html, child_final = self._fetcher(child_url, headers, None, "GET")
                c_parser = _PageInspectorParser(child_final)
                c_parser.feed(child_html)
                followed.append(
                    {
                        "url": child_final,
                        "title": " ".join(c_parser.title_parts).strip(),
                        "has_password_form": c_parser.password_input_count > 0,
                        "same_host": (urlparse(child_final).hostname or "").lower() == target_host,
                    }
                )
            except SecurityError:
                raise
            except Exception as exc:
                followed.append({"url": child_url, "error": str(exc)})

        return {
            "requested_url": url,
            "final_url": final_url,
            "redirected": final_url != url,
            "title": title,
            "form_count": parser.form_count,
            "password_input_count": parser.password_input_count,
            "discovered_links": parser.links[:25],
            "followed_links": followed,
            "sanitized_excerpt": sanitized_excerpt,
        }

    def run_research(
        self,
        target: str,
        extra_terms: Optional[List[str]] = None,
        max_queries: int = 4,
        inspect_top_urls: int = 2,
    ) -> Dict[str, Any]:
        """Uçtan uca araştırma yürütür ve ham bulguları EvidenceItem listesine dönüştürür."""
        variants = generate_query_variants(target, extra_terms=extra_terms)[: max(1, int(max_queries))]
        search_hits: List[Dict[str, str]] = []
        seen_links = set()

        for q in variants:
            for hit in self.multi_search(q, num=5):
                if hit["link"] not in seen_links:
                    seen_links.add(hit["link"])
                    hit["matched_query"] = q
                    search_hits.append(hit)

        inspected_pages: List[Dict[str, Any]] = []
        for hit in search_hits[: max(0, int(inspect_top_urls))]:
            try:
                inspected_pages.append(self.inspect_url(hit["link"], follow_links=1))
            except SecurityError:
                self.guard.audit("blocked_url_during_research", actor="research_engine", details={"url": hit["link"]})
            except Exception as exc:
                inspected_pages.append({"requested_url": hit["link"], "error": str(exc)})

        evidences: List[EvidenceItem] = []
        for hit in search_hits[:12]:
            evidences.append(
                EvidenceItem(
                    source_url=hit["link"],
                    evidence_type="web_search_hit",
                    summary=self.guard.sanitize_untrusted_text(
                        f"[{hit.get('source')}] {hit.get('title')} — {hit.get('snippet')}",
                        source_label=hit["link"],
                    ),
                    reliability=0.55 if hit.get("source") == "serper" else 0.45,
                    untrusted_content=True,
                    metadata={"query": hit.get("matched_query", ""), "source": hit.get("source", "")},
                )
            )

        for page in inspected_pages:
            if "error" in page:
                continue
            signal_text = (
                f"Başlık: {page.get('title')} | Yönlendirme: {page.get('redirected')} "
                f"({page.get('requested_url')} -> {page.get('final_url')}) | "
                f"Form: {page.get('form_count')}, Parola alanı: {page.get('password_input_count')}"
            )
            evidences.append(
                EvidenceItem(
                    source_url=page.get("final_url") or page.get("requested_url", ""),
                    evidence_type="page_inspection",
                    summary=f"{signal_text}\n{page.get('sanitized_excerpt', '')[:900]}",
                    reliability=0.65,
                    untrusted_content=True,
                    metadata={
                        "redirected": page.get("redirected", False),
                        "password_input_count": page.get("password_input_count", 0),
                        "followed_links": page.get("followed_links", []),
                    },
                )
            )

        self.guard.audit(
            "research_run_completed",
            actor="research_engine",
            details={"target": target, "queries": len(variants), "evidences": len(evidences)},
        )
        return {
            "target": target,
            "queries_used": variants,
            "search_hits": search_hits,
            "inspected_pages": inspected_pages,
            "evidences": evidences,
        }
