"""
FastAPI ASGI application entrypoint.

Run from project root:
  uvicorn main:app --reload --host 127.0.0.1 --port 8765

Implementation lives under `app/` (orchestrator: `app.main`).
"""

from app.main import app

__all__ = ["app"]
