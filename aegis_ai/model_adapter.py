"""Sağlayıcıdan bağımsız Model Adapter (Mistral, Gemini, OpenAI, Anthropic, Ollama/Yerel)."""

from dataclasses import dataclass
import json
import os
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class ModelAdapterError(Exception):
    """Model sağlayıcı çağrısı hatası."""


@dataclass
class ProviderConfig:
    provider: str  # "mistral" | "gemini" | "openai" | "anthropic" | "ollama" | "custom"
    model: str
    base_url: str
    api_key: str = ""
    timeout: int = 45

    @classmethod
    def from_env(cls, preferred_provider: Optional[str] = None) -> "ProviderConfig":
        explicit_url = os.environ.get("MALT_BASE_URL", "").strip()
        explicit_key = os.environ.get("MALT_API_KEY", "").strip()
        explicit_model = os.environ.get("MALT_MODEL", "").strip()
        prov = (preferred_provider or os.environ.get("MALT_PROVIDER", "")).strip().lower()

        candidates = [prov] if prov else ["mistral", "gemini", "openai", "anthropic", "ollama"]
        for p in candidates:
            if p == "mistral":
                key = explicit_key or os.environ.get("MISTRAL_API_KEY", "").strip()
                if key:
                    return cls(
                        provider="mistral",
                        model=explicit_model or os.environ.get("MISTRAL_MODEL", "mistral-small-latest").strip(),
                        base_url=(explicit_url or "https://api.mistral.ai/v1").rstrip("/"),
                        api_key=key,
                    )
            elif p == "gemini":
                key = (
                    explicit_key
                    or os.environ.get("GEMINI_API_KEY", "").strip()
                    or os.environ.get("GOOGLE_API_KEY", "").strip()
                )
                if key:
                    return cls(
                        provider="gemini",
                        model=explicit_model or os.environ.get("GEMINI_MODEL", "gemini-2.5-flash").strip(),
                        base_url=(explicit_url or "https://generativelanguage.googleapis.com/v1beta/openai").rstrip("/"),
                        api_key=key,
                    )
            elif p == "openai":
                key = explicit_key or os.environ.get("OPENAI_API_KEY", "").strip()
                if key:
                    return cls(
                        provider="openai",
                        model=explicit_model or os.environ.get("OPENAI_MODEL", "gpt-4o-mini").strip(),
                        base_url=(explicit_url or "https://api.openai.com/v1").rstrip("/"),
                        api_key=key,
                    )
            elif p == "anthropic":
                key = explicit_key or os.environ.get("ANTHROPIC_API_KEY", "").strip()
                if key:
                    return cls(
                        provider="anthropic",
                        model=explicit_model or os.environ.get("ANTHROPIC_MODEL", "claude-sonnet-4-5").strip(),
                        base_url=(explicit_url or "https://api.anthropic.com").rstrip("/"),
                        api_key=key,
                    )
            elif p == "ollama":
                ollama_url = explicit_url or os.environ.get("OLLAMA_BASE_URL", "").strip()
                if ollama_url:
                    return cls(
                        provider="ollama",
                        model=explicit_model or os.environ.get("OLLAMA_MODEL", "llama3.1").strip(),
                        base_url=ollama_url.rstrip("/"),
                        api_key="",
                    )

        raise ModelAdapterError(
            "Aktif bir model sağlayıcısı bulunamadı. MISTRAL_API_KEY, GEMINI_API_KEY, OPENAI_API_KEY, "
            "ANTHROPIC_API_KEY veya OLLAMA_BASE_URL tanımlayın."
        )


class ModelAdapter:
    def __init__(self, config: ProviderConfig):
        self.config = config

    def chat(
        self,
        messages: List[Dict[str, str]],
        system: str = "",
        max_tokens: int = 1200,
        temperature: float = 0.2,
    ) -> str:
        cfg = self.config
        if not cfg.base_url or not cfg.model:
            raise ModelAdapterError("Model sağlayıcı adresi (base_url) veya model adı boş olamaz.")

        if cfg.provider == "anthropic":
            url = f"{cfg.base_url}/v1/messages"
            headers = {
                "Content-Type": "application/json",
                "x-api-key": cfg.api_key,
                "anthropic-version": "2023-06-01",
            }
            payload: Dict[str, Any] = {
                "model": cfg.model,
                "max_tokens": max_tokens,
                "temperature": temperature,
                "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
            }
            if system:
                payload["system"] = system
        else:
            url = f"{cfg.base_url}/chat/completions"
            headers = {"Content-Type": "application/json"}
            if cfg.api_key:
                headers["Authorization"] = f"Bearer {cfg.api_key}"
            full_msgs = ([{"role": "system", "content": system}] if system else []) + [
                {"role": m["role"], "content": m["content"]} for m in messages
            ]
            payload = {
                "model": cfg.model,
                "messages": full_msgs,
                "max_tokens": max_tokens,
                "temperature": temperature,
            }

        req = Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers, method="POST")
        try:
            with urlopen(req, timeout=cfg.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except HTTPError as exc:
            err_body = exc.read(600).decode("utf-8", errors="replace")
            raise ModelAdapterError(f"[{cfg.provider}/{cfg.model}] HTTP {exc.code}: {err_body}") from exc
        except URLError as exc:
            raise ModelAdapterError(f"[{cfg.provider}/{cfg.model}] Bağlantı hatası ({url}): {exc.reason}") from exc
        except Exception as exc:
            raise ModelAdapterError(f"[{cfg.provider}/{cfg.model}] Beklenmeyen hata: {exc}") from exc

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ModelAdapterError(f"[{cfg.provider}/{cfg.model}] Geçersiz JSON yanıtı: {raw[:250]}") from exc

        if cfg.provider == "anthropic":
            parts = [b.get("text", "") for b in (data.get("content") or []) if b.get("type") == "text"]
            text = "".join(parts).strip()
        else:
            choices = data.get("choices") or []
            msg = (choices[0].get("message") if choices else {}) or {}
            text = (msg.get("content") or "").strip()

        if not text:
            raise ModelAdapterError(f"[{cfg.provider}/{cfg.model}] Boş model yanıtı döndü.")
        return text
