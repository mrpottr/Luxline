"""Administrative endpoints for listing moderation."""

from datetime import datetime
import secrets

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status
from fastapi.security import OAuth2PasswordBearer
from jwt import InvalidTokenError
from pydantic import BaseModel

from backend.app.core.config import settings
from backend.app.core.security import decode_access_token
from backend.app.db.session import Session, get_db
from backend.app.dependencies import require_roles
from backend.app.models import (
    AuditLog,
    Listing,
    ListingStatus,
    ModerationStatus,
    User,
    UserRole,
)
from backend.app.schemas import ListingOut


router = APIRouter(prefix="/admin/moderation", tags=["admin-moderation"])
_moderation_bearer = OAuth2PasswordBearer(tokenUrl="/api/v1/auth/login", auto_error=False)


class RejectModerationBody(BaseModel):
    reason: str | None = None


def require_admin_or_service_token(token: str | None = Depends(_moderation_bearer)) -> User | None:
    """Allow either a super_admin JWT or the configured N8N_SERVICE_TOKEN."""
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid authentication credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    if not token:
        raise credentials_exception

    if settings.n8n_service_token and secrets.compare_digest(token, settings.n8n_service_token):
        return None

    try:
        payload = decode_access_token(token)
        user_id = int(payload.get("sub"))
    except (InvalidTokenError, ValueError, TypeError):
        raise credentials_exception

    user = User.objects(id=user_id).first()
    if not user or not user.is_active:
        raise credentials_exception
    if user.role != UserRole.super_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient permissions")
    return user


@router.get("/queue", response_model=list[ListingOut])
def moderation_queue(
    db: Session = Depends(get_db),
    _admin: User = Depends(require_roles(UserRole.super_admin)),
):
    """Return pending listings requiring moderation review."""
    return list(
        Listing.objects(moderation_status=ModerationStatus.pending).order_by("created_at")
    )


@router.post("/listings/{listing_id}/approve", response_model=ListingOut)
def approve_listing(
    listing_id: int,
    db: Session = Depends(get_db),
    admin: User | None = Depends(require_admin_or_service_token),
):
    """Approve a listing in moderation, set it active for public visibility, and record an audit event."""
    listing = Listing.objects(id=listing_id).first()
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")

    if listing.moderation_status == ModerationStatus.approved and listing.status == ListingStatus.active:
        return listing

    listing.moderation_status = ModerationStatus.approved
    listing.status = ListingStatus.active
    if not listing.published_at:
        listing.published_at = datetime.utcnow()
    db.add(listing)
    db.add(
        AuditLog(
            actor_user_id=admin.id if admin else None,
            event_type="listing.approved",
            details={
                "listing_id": listing_id,
                "actor_type": "super_admin" if admin else "n8n_service",
            },
        )
    )
    db.commit()
    db.refresh(listing)
    return listing


@router.post("/listings/{listing_id}/reject", response_model=ListingOut)
def reject_listing(
    listing_id: int,
    reason: str | None = Query(default=None),
    payload: RejectModerationBody | None = Body(default=None),
    db: Session = Depends(get_db),
    admin: User | None = Depends(require_admin_or_service_token),
):
    """Reject a listing in moderation with an optional reason and record an audit event."""
    listing = Listing.objects(id=listing_id).first()
    if not listing:
        raise HTTPException(status_code=404, detail="Listing not found")

    effective_reason = (payload.reason if payload and payload.reason else reason) or None
    if listing.moderation_status == ModerationStatus.rejected:
        return listing

    listing.moderation_status = ModerationStatus.rejected
    db.add(listing)
    db.add(
        AuditLog(
            actor_user_id=admin.id if admin else None,
            event_type="listing.rejected",
            details={
                "listing_id": listing_id,
                "reason": effective_reason,
                "actor_type": "super_admin" if admin else "n8n_service",
            },
        )
    )
    db.commit()
    db.refresh(listing)
    return listing
