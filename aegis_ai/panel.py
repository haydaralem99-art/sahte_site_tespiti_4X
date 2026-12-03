"""Faz 5: Araştırma paneli verileri, rapor üretimi ve periyodik yeniden tarama yardımcıları."""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from .agents import AegisOrchestrator, EXPERT_AGENTS_13, InvestigationReport
from .memory import AegisMemoryStore
from .security import SecurityGuard


class ResearchPanelController:
    def __init__(
        self,
        orchestrator: Optional[AegisOrchestrator] = None,
        memory: Optional[AegisMemoryStore] = None,
        guard: Optional[SecurityGuard] = None,
    ):
        self.guard = guard or SecurityGuard()
        self.memory = memory or AegisMemoryStore(guard=self.guard)
        self.orchestrator = orchestrator or AegisOrchestrator(guard=self.guard, memory=self.memory)
        self.last_report: Optional[InvestigationReport] = None
        self.schedules: List[Dict[str, Any]] = []

    def start_investigation(self, target: str, reference_brand: Optional[str] = None) -> Dict[str, Any]:
        report = self.orchestrator.run_investigation(target=target, reference_brand=reference_brand)
        self.last_report = report
        return report.to_dict()

    def schedule_rescan(self, target: str, interval_hours: int = 24) -> Dict[str, Any]:
        clean_target = str(target or "").strip()
        if not clean_target:
            raise ValueError("Yeniden tarama hedefi boş olamaz.")
        hours = max(1, int(interval_hours))
        now = datetime.now(timezone.utc)
        entry = {
            "target": clean_target,
            "interval_hours": hours,
            "scheduled_at": now.isoformat(),
            "next_run_at": (now + timedelta(hours=hours)).isoformat(),
            "active": True,
        }
        self.schedules.append(entry)
        self.guard.audit(
            "rescan_scheduled",
            actor="panel_controller",
            details={"target": clean_target, "interval_hours": hours},
        )
        return entry

    def get_panel_state(self, session_id: str = "default") -> Dict[str, Any]:
        report_dict = self.last_report.to_dict() if self.last_report else None
        all_evidences: List[Dict[str, Any]] = []
        if report_dict:
            for f in report_dict.get("findings", []):
                all_evidences.extend(f.get("evidences", []))

        return {
            "expert_agents": list(EXPERT_AGENTS_13),
            "expert_agent_count": len(EXPERT_AGENTS_13),
            "active_report": report_dict,
            "tasks_and_calls": report_dict.get("tasks", []) if report_dict else [],
            "evidences": all_evidences,
            "quarantine_items": self.memory.list_quarantine(),
            "scan_history": self.memory._state.get("scan_runs", [])[-15:],
            "session_history": self.memory.get_session_history(session_id=session_id, limit=15),
            "schedules": list(self.schedules),
        }

    def export_markdown_report(self) -> str:
        if not self.last_report:
            return "# AegisWatch Araştırma Raporu\n\nHenüz tamamlanmış bir araştırma bulunmuyor."
        r = self.last_report
        lines = [
            f"# AegisWatch Araştırma Raporu — {r.target}",
            "",
            f"- **Karar:** `{r.verdict}`",
            f"- **Risk Seviyesi:** `{r.risk_level}`",
            f"- **Güven Skoru:** `{r.confidence}`",
            f"- **Özet:** {r.summary}",
            "",
            "## Çelişkiler ve Eksik Kanıtlar",
        ]
        if r.contradictions:
            lines.extend([f"- {c}" for c in r.contradictions])
        else:
            lines.append("- Belirgin çelişki kaydedilmedi.")

        lines.extend(["", "## Önerilen Aksiyonlar"])
        lines.extend([f"- {a}" for a in r.recommended_actions])

        lines.extend(["", "## Tarama Farkı (Önceki Taramaya Göre)"])
        lines.append(f"- {r.scan_diff}")
        if r.llm_narrative:
            lines.extend(["", "## Yönetici Özeti", r.llm_narrative])
        return "\n".join(lines)
