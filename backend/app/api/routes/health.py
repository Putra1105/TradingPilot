from fastapi import APIRouter

from app.core.config import get_settings

router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict[str, object]:
    settings = get_settings()
    return {
        "status": "ok",
        "paper_trading_enabled": settings.paper_trading_enabled,
        "live_trading_enabled": settings.live_trading_enabled,
        "execution_mode": settings.execution_mode,
    }
