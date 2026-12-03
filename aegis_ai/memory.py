"""Faz 2: Oturum hafızası, araştırma geçmişi, hibrit RAG ve karantina katmanı."""

from collections import Counter
import json
import math
from pathlib import Path
import re
from typing import Any, Dict, List, Optional
import uuid

from .contracts import EvidenceItem, utc_now_iso
from .security import SecurityGuard

_TOKEN_RE = re.compile(r"[a-zA-ZçğıöşüÇĞİÖŞÜ0-9._-]{2,}")


def _tokenize(text: str) -> List[str]:
    return [t.lower() for t in _TOKEN_RE.findall(str(text or ""))]


def _cosine_tf(vec_a: Counter, vec_b: Counter) -> float:
    if not vec_a or not vec_b:
        return 0.0
    common = set(vec_a.keys()) & set(vec_b.keys())
    dot = sum(vec_a[k] * vec_b[k] for k in common)
    norm_a = math.sqrt(sum(v * v for v in vec_a.values()))
    norm_b = math.sqrt(sum(v * v for v in vec_b.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


class AegisMemoryStore:
    def __init__(
        self,
        storage_path: Optional[Path] = None,
        guard: Optional[SecurityGuard] = None,
    ):
        self.guard = guard or SecurityGuard()
        self.storage_path = storage_path or (Path(__file__).resolve().parent.parent / "reports" / "aegis_memory_v2.json")
        self._state = self._load()

    def _default_state(self) -> Dict[str, Any]:
        return {
            "sessions": {},          # session_id -> list of turns
            "trusted_records": [],   # approved evidence/knowledge items
            "quarantine": [],        # unverified items or pending user feedback
            "scan_runs": [],         # dated scan snapshots for diffing
        }

    def _load(self) -> Dict[str, Any]:
        if not self.storage_path.exists():
            return self._default_state()
        try:
            data = json.loads(self.storage_path.read_text(encoding="utf-8"))
            base = self._default_state()
            base.update({k: v for k, v in data.items() if k in base})
            return base
        except Exception:
            return self._default_state()

    def _save(self) -> None:
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        self.storage_path.write_text(json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")

    # --- 1. Oturum Hafızası ---
    def add_session_turn(self, session_id: str, role: str, content: str) -> None:
        sid = str(session_id or "default").strip()
        if role not in ("user", "assistant", "system"):
            raise ValueError("Geçersiz oturum rolü.")
        turns = self._state["sessions"].setdefault(sid, [])
        turns.append({"role": role, "content": str(content or ""), "ts": utc_now_iso()})
        self._state["sessions"][sid] = turns[-40:]
        self._save()

    def get_session_history(self, session_id: str, limit: int = 12) -> List[Dict[str, str]]:
        sid = str(session_id or "default").strip()
        turns = self._state["sessions"].get(sid, [])
        return [{"role": t["role"], "content": t["content"]} for t in turns[-limit:]]

    # --- 2. Karantina & Kontrollü Bilgi Terfisi ---
    def ingest_unverified(
        self,
        evidence: EvidenceItem,
        submitted_by: str = "agent",
        note: str = "",
    ) -> str:
        """Doğrulanmamış bulgu veya geri bildirimi önce karantinaya alır."""
        item_id = f"q_{uuid.uuid4().hex[:10]}"
        entry = {
            "id": item_id,
            "status": "quarantined",
            "submitted_by": submitted_by,
            "note": note,
            "created_at": utc_now_iso(),
            "evidence": evidence.to_dict(),
        }
        self._state["quarantine"].append(entry)
        self._save()
        self.guard.audit(
            "memory_quarantined",
            actor=submitted_by,
            details={"item_id": item_id, "source_url": evidence.source_url},
        )
        return item_id

    def promote_quarantined_item(
        self,
        item_id: str,
        approved: bool = False,
        reviewer: str = "user",
        independent_verified: bool = False,
    ) -> Dict[str, Any]:
        """Açık onay ve bağımsız doğrulama olmadan güvenilir bilgiye eklemeyi engeller."""
        self.guard.check_approval("approve_memory_promotion", approved=approved)
        if not independent_verified:
            raise ValueError("Karantinadaki kayıt bağımsız doğrulama işaretlenmeden güvenilir hafızaya alınamaz.")

        target_idx = next((i for i, x in enumerate(self._state["quarantine"]) if x["id"] == item_id), None)
        if target_idx is None:
            raise KeyError(f"Karantinada kayıt bulunamadı: {item_id}")

        item = self._state["quarantine"].pop(target_idx)
        ev = dict(item["evidence"])
        ev["untrusted_content"] = False
        ev["reliability"] = max(float(ev.get("reliability", 0.5)), 0.75)

        promoted = {
            "id": f"mem_{uuid.uuid4().hex[:10]}",
            "promoted_from": item_id,
            "promoted_at": utc_now_iso(),
            "reviewed_by": reviewer,
            "evidence": ev,
        }
        self._state["trusted_records"].append(promoted)
        self._save()
        self.guard.audit(
            "memory_promoted_to_trusted",
            actor=reviewer,
            details={"quarantine_id": item_id, "trusted_id": promoted["id"]},
        )
        return promoted

    def list_quarantine(self) -> List[Dict[str, Any]]:
        return list(self._state["quarantine"])

    # --- 3. Hibrit RAG (Vektör/TF Benzerliği + Lexical Arama) ---
    def hybrid_search(self, query: str, top_k: int = 5) -> List[Dict[str, Any]]:
        q_tokens = _tokenize(query)
        if not q_tokens:
            return []
        q_tf = Counter(q_tokens)
        q_set = set(q_tokens)

        scored: List[Dict[str, Any]] = []
        for rec in self._state["trusted_records"]:
            ev = rec.get("evidence") or {}
            blob = f"{ev.get('evidence_type', '')} {ev.get('summary', '')} {ev.get('source_url', '')}"
            d_tokens = _tokenize(blob)
            if not d_tokens:
                continue
            d_tf = Counter(d_tokens)
            d_set = set(d_tokens)

            vector_score = _cosine_tf(q_tf, d_tf)
            lexical_score = len(q_set & d_set) / max(1, len(q_set))
            reliability = float(ev.get("reliability", 0.5))
            hybrid_score = round((0.45 * vector_score) + (0.35 * lexical_score) + (0.20 * reliability), 4)

            if hybrid_score > 0:
                scored.append(
                    {
                        "id": rec["id"],
                        "score": hybrid_score,
                        "vector_score": round(vector_score, 4),
                        "lexical_score": round(lexical_score, 4),
                        "evidence": ev,
                    }
                )

        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored[: max(1, int(top_k))]

    # --- 4. Uzun Süreli Araştırma Geçmişi & Tarama Karşılaştırma ---
    def record_scan_snapshot(self, target: str, findings: List[Dict[str, Any]]) -> Dict[str, Any]:
        snapshot = {
            "scan_id": f"scan_{uuid.uuid4().hex[:10]}",
            "target": str(target or "").strip().lower(),
            "ts": utc_now_iso(),
            "findings": findings,
        }
        prev_list = [s for s in self._state["scan_runs"] if s["target"] == snapshot["target"]]
        prev = prev_list[-1] if prev_list else None

        prev_targets = {str(f.get("target") or f.get("url") or f.get("domain") or "") for f in (prev["findings"] if prev else [])}
        curr_targets = {str(f.get("target") or f.get("url") or f.get("domain") or "") for f in findings}

        diff = {
            "has_previous": prev is not None,
            "previous_scan_id": prev["scan_id"] if prev else None,
            "previous_ts": prev["ts"] if prev else None,
            "added": sorted(t for t in (curr_targets - prev_targets) if t),
            "removed": sorted(t for t in (prev_targets - curr_targets) if t),
            "unchanged_count": len(prev_targets & curr_targets),
        }
        snapshot["diff_from_previous"] = diff
        self._state["scan_runs"].append(snapshot)
        self._save()
        return snapshot
