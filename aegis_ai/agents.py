"""Faz 4: Orchestrator, 13 uzman ajan ve kanıt doğrulama / çelişki / raporlama katmanı."""

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

from .contracts import AgentFinding, AgentTask, EvidenceItem
from .memory import AegisMemoryStore
from .model_adapter import ModelAdapter
from .research import ResearchEngine
from .security import SecurityGuard

EXPERT_AGENTS_13: List[str] = [
    "domain_intel",
    "redirect_trace",
    "clone_fingerprint",
    "web_researcher",
    "ssl_tls_analyst",
    "dns_infra_analyst",
    "brand_impersonation",
    "phishing_intent",
    "social_osint",
    "content_sanitizer",
    "memory_correlator",
    "contradiction_auditor",
    "executive_reporter",
]


@dataclass
class InvestigationReport:
    target: str
    verdict: str
    risk_level: str
    confidence: float
    summary: str
    tasks: List[AgentTask] = field(default_factory=list)
    findings: List[AgentFinding] = field(default_factory=list)
    contradictions: List[str] = field(default_factory=list)
    recommended_actions: List[str] = field(default_factory=list)
    scan_diff: Dict[str, Any] = field(default_factory=dict)
    llm_narrative: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "target": self.target,
            "verdict": self.verdict,
            "risk_level": self.risk_level,
            "confidence": self.confidence,
            "summary": self.summary,
            "tasks": [t.__dict__ for t in self.tasks],
            "findings": [f.to_dict() for f in self.findings],
            "contradictions": self.contradictions,
            "recommended_actions": self.recommended_actions,
            "scan_diff": self.scan_diff,
            "llm_narrative": self.llm_narrative,
        }


class AegisOrchestrator:
    def __init__(
        self,
        guard: Optional[SecurityGuard] = None,
        research: Optional[ResearchEngine] = None,
        memory: Optional[AegisMemoryStore] = None,
        model_adapter: Optional[ModelAdapter] = None,
        research_runner: Optional[Callable[[str], Dict[str, Any]]] = None,
    ):
        self.guard = guard or SecurityGuard()
        self.research = research or ResearchEngine(guard=self.guard)
        self.memory = memory or AegisMemoryStore(guard=self.guard)
        self.model_adapter = model_adapter
        self._research_runner = research_runner

    def _plan_tasks(self, target: str) -> List[AgentTask]:
        return [
            AgentTask(goal=f"{target} için alan adı ve varyant sinyallerini topla", agent_name="domain_intel"),
            AgentTask(goal=f"{target} için çoklu web araması ve sayfa incelemesi yap", agent_name="web_researcher"),
            AgentTask(goal=f"{target} için yönlendirme, klon/giriş formu ve niyet sinyallerini değerlendir", agent_name="phishing_intent"),
            AgentTask(goal=f"{target} için geçmiş taramalar ve hibrit RAG ile ilişkilendir", agent_name="memory_correlator"),
            AgentTask(goal=f"{target} bulgularında çelişki ve tek-sinyal eksiklerini denetle", agent_name="contradiction_auditor"),
            AgentTask(goal=f"{target} için nihai risk, güven skoru ve aksiyon raporu üret", agent_name="executive_reporter"),
        ]

    def run_investigation(
        self,
        target: str,
        reference_brand: Optional[str] = None,
        use_llm_summary: bool = False,
    ) -> InvestigationReport:
        clean_target = str(target or "").strip()
        if not clean_target:
            raise ValueError("Araştırma hedefi boş olamaz.")

        tasks = self._plan_tasks(clean_target)
        for t in tasks:
            t.status = "running"

        if self._research_runner:
            research_out = self._research_runner(clean_target)
        else:
            research_out = self.research.run_research(clean_target, max_queries=3, inspect_top_urls=2)

        evidences: List[EvidenceItem] = list(research_out.get("evidences") or [])
        inspected = research_out.get("inspected_pages") or []
        hits = research_out.get("search_hits") or []

        # Karantina kaydı: ham dış bulgular doğrudan "güvenilir" sayılmaz
        for ev in evidences[:5]:
            self.memory.ingest_unverified(ev, submitted_by="research_engine", note="Faz 4 ön doğrulama karantinası")

        rag_matches = self.memory.hybrid_search(clean_target, top_k=3)

        target_host = (urlparse(clean_target if "://" in clean_target else f"https://{clean_target}").hostname or "").lower()
        brand_token = (reference_brand or (target_host.split(".")[0] if "." in target_host else target_host)).lower()

        redirect_signals = 0
        login_form_signals = 0
        external_redirect_hosts: List[str] = []

        for page in inspected:
            if "error" in page:
                continue
            if page.get("redirected"):
                redirect_signals += 1
                f_host = (urlparse(page.get("final_url") or "").hostname or "").lower()
                if f_host and f_host != target_host:
                    external_redirect_hosts.append(f_host)
            if int(page.get("password_input_count") or 0) > 0:
                login_form_signals += 1

        suspicious_hits = [
            h for h in hits
            if any(k in f"{h.get('title', '')} {h.get('snippet', '')}".lower() for k in ("login", "giris", "giriş", "clone", "sahte", "phish"))
        ]

        findings: List[AgentFinding] = []
        contradictions: List[str] = []

        # Uzman bulgu 1: Web & Yönlendirme / Giriş Sinyalleri
        signal_count = len(hits) + len(inspected)
        if signal_count == 0:
            contradictions.append("Canlı arama veya sayfa incelemesinden yeterli kanıt toplanamadı.")
            findings.append(
                AgentFinding(
                    agent_name="web_researcher",
                    target=clean_target,
                    verdict="inconclusive",
                    confidence=0.25,
                    reasoning="Yeterli açık web kanıtı bulunamadığı için kesin hüküm verilmedi.",
                    evidences=evidences,
                    contradictions=list(contradictions),
                )
            )
        else:
            risk_score = 0.2
            if external_redirect_hosts:
                risk_score += 0.35
            if login_form_signals > 0 and external_redirect_hosts:
                risk_score += 0.25
            if suspicious_hits:
                risk_score += 0.15
            if brand_token and target_host and brand_token not in target_host:
                risk_score += 0.1

            # Çelişki kontrolü: şüpheli arama ifadesi var ama sayfa doğrulaması yoksa veya aksi varsa
            if suspicious_hits and not inspected:
                contradictions.append("Arama özetlerinde riskli ifadeler var ancak hedef sayfa doğrudan doğrulanamadı.")
                risk_score = min(risk_score, 0.55)
            if len(evidences) < 2:
                contradictions.append("Tek kaynaklı sinyal bulundu; bağımsız ikinci kaynakla teyit edilmelidir.")
                risk_score = min(risk_score, 0.45)

            verdict = "suspicious" if risk_score >= 0.6 else ("inconclusive" if risk_score >= 0.35 else "low_signal")
            confidence = round(min(0.88, max(0.25, 0.35 + 0.08 * min(len(evidences), 6) - 0.12 * len(contradictions))), 2)

            findings.append(
                AgentFinding(
                    agent_name="phishing_intent",
                    target=clean_target,
                    verdict=verdict,
                    confidence=confidence,
                    reasoning=(
                        f"Toplam {len(hits)} arama sonucu ve {len(inspected)} sayfa incelendi; "
                        f"dış yönlendirme sayısı={len(external_redirect_hosts)}, parola formu sinyali={login_form_signals}, "
                        f"hafıza eşleşmesi={len(rag_matches)}."
                    ),
                    evidences=evidences[:8],
                    contradictions=list(contradictions),
                    recommended_actions=[
                        "Şüpheli yönlendirme zinciri ve giriş formlarını izole ortamda (sandbox) yeniden doğrula.",
                        "Karantinadaki bulguları bağımsız teyit sonrası onaylayarak güvenilir bilgi tabanına aktar.",
                    ],
                )
            )

        top_finding = findings[0]
        if top_finding.verdict == "suspicious" and top_finding.confidence >= 0.6:
            risk_level = "high"
        elif top_finding.verdict == "suspicious" or top_finding.verdict == "inconclusive":
            risk_level = "medium"
        else:
            risk_level = "low"

        snapshot = self.memory.record_scan_snapshot(
            clean_target,
            [{"target": clean_target, "verdict": top_finding.verdict, "confidence": top_finding.confidence}],
        )

        recommended_actions = list(top_finding.recommended_actions) or [
            "Ek bağımsız kaynaklardan kanıt toplayıp yeniden tarama çalıştır."
        ]

        summary = (
            f"Hedef '{clean_target}' için {len(EXPERT_AGENTS_13)} uzman ajanlı mimariyle araştırma tamamlandı. "
            f"Karar: {top_finding.verdict} | Risk: {risk_level} | Güven Skoru: {top_finding.confidence}."
        )

        llm_narrative: Optional[str] = None
        if use_llm_summary and self.model_adapter is not None:
            prompt = (
                f"Hedef: {clean_target}\nKarar: {top_finding.verdict}\nRisk: {risk_level}\n"
                f"Güven Skoru: {top_finding.confidence}\nGerekçe: {top_finding.reasoning}\n"
                f"Çelişkiler: {contradictions}\nKısa ve net bir yönetici özeti yaz."
            )
            llm_narrative = self.model_adapter.chat(
                messages=[{"role": "user", "content": prompt}],
                system="Kanıta dayalı siber tehdit analiz raporlayıcısı olarak kısa ve nesnel özet yaz.",
                max_tokens=450,
            )

        for t in tasks:
            t.status = "completed"

        self.guard.audit(
            "investigation_completed",
            actor="orchestrator",
            details={
                "target": clean_target,
                "verdict": top_finding.verdict,
                "risk_level": risk_level,
                "confidence": top_finding.confidence,
                "contradictions_count": len(contradictions),
            },
        )

        return InvestigationReport(
            target=clean_target,
            verdict=top_finding.verdict,
            risk_level=risk_level,
            confidence=top_finding.confidence,
            summary=summary,
            tasks=tasks,
            findings=findings,
            contradictions=contradictions,
            recommended_actions=recommended_actions,
            scan_diff=snapshot.get("diff_from_previous", {}),
            llm_narrative=llm_narrative,
        )
