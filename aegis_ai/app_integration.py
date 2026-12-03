"""Mevcut AegisWatch / Malt AI uygulamasını aegis_ai modüllerine bağlayan katman."""

from typing import Any, Dict, List, Optional

from .agents import AegisOrchestrator, EXPERT_AGENTS_13
from .malt_bridge import DEFAULT_AEGIS_SYSTEM_PROMPT, MaltBridge
from .memory import AegisMemoryStore
from .model_adapter import ModelAdapterError, ProviderConfig
from .panel import ResearchPanelController
from .research import ResearchEngine
from .security import SecurityGuard


class AegisPlatformService:
    def __init__(self) -> None:
        self.guard = SecurityGuard()
        self.memory = AegisMemoryStore(guard=self.guard)
        self.research = ResearchEngine(guard=self.guard)
        self.orchestrator = AegisOrchestrator(
            guard=self.guard,
            research=self.research,
            memory=self.memory,
        )
        self.panel = ResearchPanelController(
            orchestrator=self.orchestrator,
            memory=self.memory,
            guard=self.guard,
        )
        self._bridge: Optional[MaltBridge] = None
        self._bridge_init_error: Optional[str] = None
        self._init_bridge()

    def _init_bridge(self) -> None:
        try:
            cfg = ProviderConfig.from_env()
            self._bridge = MaltBridge(config=cfg, guard=self.guard)
            self._bridge_init_error = None
        except Exception as exc:
            self._bridge = None
            self._bridge_init_error = str(exc)

    def chat_with_malt(
        self,
        message: str,
        session_id: str = "default",
        context_notes: Optional[List[str]] = None,
        system_prompt: str = DEFAULT_AEGIS_SYSTEM_PROMPT,
    ) -> Dict[str, Any]:
        clean_msg = str(message or "").strip()
        if not clean_msg:
            return {"ok": False, "error": "Mesaj boş olamaz.", "reply": ""}

        if self._bridge is None:
            self._init_bridge()

        history = self.memory.get_session_history(session_id=session_id, limit=10)
        self.memory.add_session_turn(session_id=session_id, role="user", content=clean_msg)

        if self._bridge is None:
            err_msg = self._bridge_init_error or "Model sağlayıcı yapılandırması bulunamadı."
            return {"ok": False, "error": err_msg, "reply": f"[Yapılandırma Hatası] {err_msg}"}

        try:
            reply = self._bridge.ask(
                user_message=clean_msg,
                history=history,
                context_notes=context_notes,
                system_prompt=system_prompt,
            )
            self.memory.add_session_turn(session_id=session_id, role="assistant", content=reply)
            return {"ok": True, "reply": reply, "error": None}
        except ModelAdapterError as exc:
            return {"ok": False, "error": str(exc), "reply": f"[Model Hatası] {exc}"}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "reply": f"[Beklenmeyen Hata] {exc}"}

    def run_agent_investigation(
        self,
        target: str,
        reference_brand: Optional[str] = None,
        schedule_hours: Optional[int] = None,
    ) -> Dict[str, Any]:
        report = self.panel.start_investigation(target=target, reference_brand=reference_brand)
        schedule_info = None
        if schedule_hours and int(schedule_hours) > 0:
            schedule_info = self.panel.schedule_rescan(target=target, interval_hours=int(schedule_hours))
        return {
            "report": report,
            "markdown_report": self.panel.export_markdown_report(),
            "schedule": schedule_info,
            "panel_state": self.panel.get_panel_state(),
        }

    def get_status(self) -> Dict[str, Any]:
        return {
            "model_ready": self._bridge is not None,
            "model_error": self._bridge_init_error,
            "expert_agents": list(EXPERT_AGENTS_13),
            "quarantine_count": len(self.memory.list_quarantine()),
        }
