"""Ajanlar, araçlar ve kanıt doğrulama arasında kullanılan standart veri yapıları."""

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
import uuid


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class EvidenceItem:
    source_url: str
    evidence_type: str
    summary: str
    timestamp: str = field(default_factory=utc_now_iso)
    reliability: float = 0.5
    untrusted_content: bool = True
    contradictions: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ToolCall:
    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)
    call_id: str = field(default_factory=lambda: f"call_{uuid.uuid4().hex[:10]}")
    requires_approval: bool = False


@dataclass
class AgentTask:
    goal: str
    task_id: str = field(default_factory=lambda: f"task_{uuid.uuid4().hex[:10]}")
    agent_name: str = "orchestrator"
    parent_id: Optional[str] = None
    context: Dict[str, Any] = field(default_factory=dict)
    status: str = "pending"


@dataclass
class AgentFinding:
    agent_name: str
    target: str
    verdict: str
    confidence: float
    reasoning: str
    evidences: List[EvidenceItem] = field(default_factory=list)
    contradictions: List[str] = field(default_factory=list)
    recommended_actions: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["evidences"] = [e.to_dict() for e in self.evidences]
        return d
