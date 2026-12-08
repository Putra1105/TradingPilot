from fastapi import FastAPI

from app.api.routes import dashboard, health, signals
from app.core.config import get_settings


def create_app() -> FastAPI:
    get_settings()  # fail fast on unsafe trading configuration
    app = FastAPI(title="TradePilot", version="0.1.0")
    app.include_router(health.router)
    app.include_router(signals.router)
    app.include_router(dashboard.router)
    return app


app = create_app()
