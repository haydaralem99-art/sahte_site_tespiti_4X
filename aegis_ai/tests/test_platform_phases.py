"""Faz 2–5 doğrulama testleri."""

from pathlib import Path
import tempfile
import unittest

from aegis_ai.agents import AegisOrchestrator, EXPERT_AGENTS_13
from aegis_ai.contracts import EvidenceItem
from aegis_ai.memory import AegisMemoryStore
from aegis_ai.panel import ResearchPanelController
from aegis_ai.research import generate_query_variants, ResearchEngine
from aegis_ai.security import SecurityError, SecurityGuard


class PlatformPhasesTests(unittest.TestCase):
    def test_memory_quarantine_promotion_and_hybrid_rag(self):
        with tempfile.TemporaryDirectory() as tmp:
            guard = SecurityGuard(audit_log_path=Path(tmp) / "audit.jsonl")
            mem = AegisMemoryStore(storage_path=Path(tmp) / "mem.json", guard=guard)
            ev = EvidenceItem(
                source_url="https://example.org/phish-report",
                evidence_type="web_search_hit",
                summary="Sahte giriş sayfası yönlendirme raporu ve alan adı analizi",
                reliability=0.6,
            )
            q_id = mem.ingest_unverified(ev, submitted_by="tester")
            self.assertEqual(len(mem.list_quarantine()), 1)
            self.assertEqual(mem.hybrid_search("sahte giriş yönlendirme"), [])

            with self.assertRaises(SecurityError):
                mem.promote_quarantined_item(q_id, approved=False, independent_verified=True)

            with self.assertRaises(ValueError):
                mem.promote_quarantined_item(q_id, approved=True, independent_verified=False)

            mem.promote_quarantined_item(q_id, approved=True, independent_verified=True)
            self.assertEqual(len(mem.list_quarantine()), 0)
            hits = mem.hybrid_search("sahte giriş yönlendirme")
            self.assertGreaterEqual(len(hits), 1)

    def test_research_variants_and_multi_search(self):
        variants = generate_query_variants("ornekbank.com", extra_terms=["mobil"])
        self.assertGreaterEqual(len(variants), 3)

        def fake_fetcher(url: str, headers: dict, body=None, method: str = "GET"):
            if "serper.dev" in url:
                raise RuntimeError("Serper geçici hata")
            html = """
            <html><head><title>Örnek Giriş</title></head>
            <body><form><input type="password" name="pw"/></form><a href="/destek">Destek</a></body>
            </html>
            """
            return html, url

        with tempfile.TemporaryDirectory() as tmp:
            guard = SecurityGuard(audit_log_path=Path(tmp) / "audit.jsonl", allow_private=True)
            engine = ResearchEngine(guard=guard, serper_api_key="dummy", http_fetcher=fake_fetcher)
            ddg_html = '<a class="result__a" href="https://test.example/login">Giriş</a><a class="result__snippet">Şüpheli giriş sayfası</a>'

            def routed_fetcher(url: str, headers: dict, body=None, method: str = "GET"):
                if "duckduckgo.com" in url:
                    return ddg_html, url
                return fake_fetcher(url, headers, body, method)

            engine._fetcher = routed_fetcher
            res = engine.run_research("test.example", max_queries=1, inspect_top_urls=1)
            self.assertGreaterEqual(len(res["search_hits"]), 1)
            self.assertGreaterEqual(len(res["evidences"]), 1)

    def test_orchestrator_and_panel_workflow(self):
        self.assertEqual(len(EXPERT_AGENTS_13), 13)
        with tempfile.TemporaryDirectory() as tmp:
            guard = SecurityGuard(audit_log_path=Path(tmp) / "audit.jsonl")
            mem = AegisMemoryStore(storage_path=Path(tmp) / "mem.json", guard=guard)

            def mock_runner(target: str):
                return {
                    "target": target,
                    "search_hits": [{"source": "serper", "title": "Suspicious login", "link": "https://fake-login.example", "snippet": "login giris"}],
                    "inspected_pages": [
                        {
                            "requested_url": "https://fake-login.example",
                            "final_url": "https://redirect-sink.example/auth",
                            "redirected": True,
                            "title": "Login",
                            "form_count": 1,
                            "password_input_count": 1,
                            "followed_links": [],
                        }
                    ],
                    "evidences": [
                        EvidenceItem(
                            source_url="https://redirect-sink.example/auth",
                            evidence_type="page_inspection",
                            summary="Dış yönlendirme ve parola formu tespit edildi.",
                            reliability=0.7,
                        )
                    ],
                }

            orch = AegisOrchestrator(guard=guard, memory=mem, research_runner=mock_runner)
            panel = ResearchPanelController(orchestrator=orch, memory=mem, guard=guard)
            out = panel.start_investigation("ornekmarka.com")
            self.assertIn(out["verdict"], ("suspicious", "inconclusive", "low_signal"))
            md = panel.export_markdown_report()
            self.assertIn("# AegisWatch Araştırma Raporu", md)
            sched = panel.schedule_rescan("ornekmarka.com", interval_hours=12)
            self.assertTrue(sched["active"])


if __name__ == "__main__":
    unittest.main()
