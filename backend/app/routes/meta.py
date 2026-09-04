"""Public app configuration the frontend mirrors instead of hardcoding."""

from fastapi import APIRouter

from app.config import get_settings

router = APIRouter(prefix="/api", tags=["meta"])


@router.get("/config")
def app_config() -> dict:
    settings = get_settings()
    return {
        "max_clip_seconds": settings.max_clip_seconds,
        "clip_retention_days": settings.clip_retention_days,
    }
