"""Best-effort async webhook dispatcher for n8n listing moderation (WF-1)."""

from __future__ import annotations

from datetime import datetime
import logging
import requests

from backend.app.core.config import settings

logger = logging.getLogger(__name__)

_LOCAL_BACKEND_PREFIXES = (
    "http://localhost:8000",
    "https://localhost:8000",
    "http://127.0.0.1:8000",
    "https://127.0.0.1:8000",
)


def normalize_internal_image_url(url: str | None) -> str | None:
    """Ensure image URLs are absolute http(s) URLs reachable from inside ml-inference."""
    if not url or not isinstance(url, str):
        return None
    cleaned = url.strip()
    if not cleaned:
        return None
    if cleaned.startswith("/"):
        return f"http://backend:8000{cleaned}"
    for prefix in _LOCAL_BACKEND_PREFIXES:
        if cleaned.startswith(prefix):
            return f"http://backend:8000{cleaned[len(prefix):]}"
    if cleaned.startswith(("http://", "https://")):
        return cleaned
    return None


def compute_seller_age_days(created_at: datetime | None) -> int:
    """Compute account age in whole days with a safe minimum of 1."""
    if not created_at:
        return 30
    return max(1, (datetime.utcnow() - created_at).days)


def build_real_estate_moderation_payload(
    *,
    listing_id: int,
    category: str,
    title: str,
    price: float | None,
    sqft: float | None,
    bedrooms: int | None,
    bathrooms: float | None,
    seller_id: int,
    seller_verified: bool,
    seller_created_at: datetime | None,
    description: str | None,
    property_type_code: int | None,
    image_urls: list[str] | None,
) -> dict | None:
    """Build a WF-1 payload for real-estate listings; return None for other categories."""
    if str(category).strip().lower() != "real_estate":
        return None
    normalized_urls = [
        normalized
        for raw_url in (image_urls or [])
        if (normalized := normalize_internal_image_url(raw_url)) is not None
    ]
    return {
        "listing_id": listing_id,
        "category": "real_estate",
        "title": title or "",
        "price": float(price or 0.0),
        "sqft": float(sqft or 1.0),
        "bedrooms": int(bedrooms or 0),
        "bathrooms": float(bathrooms or 0.0),
        "seller_id": seller_id,
        "seller_verified": bool(seller_verified),
        "seller_age_days": compute_seller_age_days(seller_created_at),
        "description": description or "",
        "property_type_code": int(property_type_code or 0),
        "image_urls": normalized_urls,
    }


def dispatch_moderation_webhook(payload: dict | None) -> None:
    """Send a real-estate listing payload to the configured n8n moderation webhook."""
    if not payload or str(payload.get("category", "")).lower() != "real_estate":
        return
    url = settings.n8n_moderation_webhook_url
    if not url:
        return
    try:
        response = requests.post(url, json=payload, timeout=5)
        if response.status_code >= 400:
            logger.warning(
                "n8n moderation webhook returned HTTP %s for listing_id=%s",
                response.status_code,
                payload.get("listing_id"),
            )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to dispatch n8n moderation webhook: %s", exc)
