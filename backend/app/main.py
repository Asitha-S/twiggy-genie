from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from app.api import chat
from app.api.routes import router
from app.db import transaction
from app.errors import AppError
from app.mcp_server import create_mcp_app

STATUS = {
    "UNAUTHORIZED": 401,
    "LOGIN_FAILED": 401,
    "NOT_FOUND": 404,
    "INVALID_INPUT": 422,
    "RATE_LIMITED": 429,
    "DAILY_LIMIT": 429,
    "LLM_NOT_CONFIGURED": 503,
}
STATIC = Path(__file__).parent / "static"


def create_app() -> FastAPI:
    mcp_server, mcp_app = create_mcp_app()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with mcp_server.session_manager.run():
            yield

    app = FastAPI(title="Twiggy Genie", lifespan=lifespan)
    app.include_router(router)
    app.include_router(chat.router)

    @app.exception_handler(AppError)
    def app_error(_: Request, error: AppError) -> JSONResponse:
        return JSONResponse(error.as_dict(), status_code=STATUS.get(error.code, 409))

    @app.get("/health")
    def health() -> dict:
        """The host polls this. It must not touch the database, or Neon would never sleep."""
        return {"status": "ok"}

    @app.get("/ready")
    def ready() -> dict:
        """Checks the database too. For people and scripts, not for polling."""
        with transaction() as db:
            db.execute(text("SELECT 1"))
        return {"status": "ready"}

    @app.get("/", include_in_schema=False)
    def page() -> FileResponse:
        return FileResponse(
            STATIC / "index.html",
            headers={"Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'"},
        )

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    app.mount("/", mcp_app)  # last, because it catches every path not matched above. Serves /mcp.
    return app


app = create_app()
