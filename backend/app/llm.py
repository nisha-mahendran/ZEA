from dataclasses import dataclass

import httpx

from app.config import settings

BASE_URL = "https://generativelanguage.googleapis.com/v1beta/models"


class LLMError(Exception):
    pass


@dataclass(frozen=True)
class LLMReply:
    text: str
    model: str


def complete_json(system: str, prompt: str) -> LLMReply:
    if not settings.gemini_api_key:
        raise LLMError("GEMINI_API_KEY is not set in backend/.env")

    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"},
    }

    try:
        response = httpx.post(
            f"{BASE_URL}/{settings.llm_model}:generateContent",
            headers={"x-goog-api-key": settings.gemini_api_key},
            json=body,
            timeout=60.0,
        )
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPStatusError as exc:
        status_code = exc.response.status_code
        raise LLMError(f"Model request failed with status {status_code}") from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise LLMError(f"Model request failed: {exc}") from exc

    try:
        candidate = data["candidates"][0]
        parts = candidate["content"]["parts"]
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise LLMError("Model reply had no readable content") from exc

    if candidate.get("finishReason") != "STOP":
        raise LLMError(f"Model reply was incomplete: {candidate.get('finishReason')}")
    if not text.strip():
        raise LLMError("Model reply was empty")

    return LLMReply(text=text, model=settings.llm_model)