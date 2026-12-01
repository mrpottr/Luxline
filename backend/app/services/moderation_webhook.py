"""Best-effort async webhook dispatcher for n8n listing moderation (WF-1)."""

from __future__ import annotations

from datetime import datetime
import logging
import requests

from backend.app.core.config import settings

logger = logging.getLogger(__name__)


def dispatch_moderation_webhook(payload: dict) -> None:
    """Send a listing payload to the configured n8n moderation webhook."""
    url = settings.n8n_moderation_webhook_url
    if not url:
        return
    try:
        requests.post(url, json=payload, timeout=5)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to dispatch n8n moderation webhook: %s", exc)


def compute_seller_age_days(created_at: datetime | None) -> int:
    """Compute account age in whole days with a safe minimum of 1."""
    if not created_at:
        return 30
    return max(1, (datetime.utcnow() - created_at).days)
