"""FastAPI router for Nexora AI Marketplace Concierge."""

from __future__ import annotations

from collections import defaultdict, deque
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from backend.app.core.config import settings
from backend.app.services.chatbot_service import NexoraChatbotService

router = APIRouter(prefix="/chat", tags=["nexora-chatbot"])

_service = NexoraChatbotService()
_rate_buckets: dict[str, deque[float]] = defaultdict(deque)


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=128)
    message: str = Field(min_length=1, max_length=2000)
    currency: str = Field(default="LKR", min_length=3, max_length=8)


class ChatListingCard(BaseModel):
    id: str
    title: str
    category: str
    price: float
    currency: str
    location: str
    thumbnail_url: str | None = None
    listing_url: str
    key_specs: dict[str, Any] = Field(default_factory=dict)
    valuation_badge: str | None = None


class ChatResponse(BaseModel):
    agent_name: str = "Nexora"
    model_provider: str = "gemini"
    assistant_message: str
    listings: list[ChatListingCard] = Field(default_factory=list)
    market_stats: dict[str, Any] = Field(default_factory=dict)
    suggested_followups: list[str] = Field(default_factory=list)
    debug_filters: dict[str, Any] = Field(default_factory=dict)


def _enforce_rate_limit(client_key: str) -> None:
    limit = max(1, settings.nexora_rate_limit_per_minute)
    now = time.monotonic()
    bucket = _rate_buckets[client_key]
    while bucket and now - bucket[0] > 60.0:
        bucket.popleft()
    if len(bucket) >= limit:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded. Please wait a moment before sending another message.",
        )
    bucket.append(now)


def get_chatbot_service() -> NexoraChatbotService:
    return _service


@router.post("", response_model=ChatResponse)
def post_chat_message(payload: ChatRequest, request: Request):
    """Send a natural-language marketplace query to Nexora."""
    client_ip = request.client.host if request.client else "unknown"
    _enforce_rate_limit(client_ip)
    try:
        return get_chatbot_service().chat(
            session_id=payload.session_id,
            message=payload.message,
            currency=payload.currency,
        )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Nexora could not process this request: {exc}",
        ) from exc


@router.get("/{session_id}/history")
def get_chat_history(session_id: str):
    """Retrieve persisted conversation history for a Nexora session."""
    return {
        "agent_name": "Nexora",
        "session_id": session_id,
        "messages": get_chatbot_service().get_history(session_id),
    }
