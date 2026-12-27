from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.routes import router
from app.errors import AppError
from app.mcp_server import create_mcp_app

STATUS = {
    "UNAUTHORIZED": 401,
    "LOGIN_FAILED": 401,
    "NOT_FOUND": 404,
    "INVALID_INPUT": 422,
    "RATE_LIMITED": 429,
}


def create_app() -> FastAPI:
    mcp_server, mcp_app = create_mcp_app()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        async with mcp_server.session_manager.run():
            yield

    app = FastAPI(title="Twiggy Genie", lifespan=lifespan)
    app.include_router(router)

    @app.exception_handler(AppError)
    def app_error(_: Request, error: AppError) -> JSONResponse:
        return JSONResponse(error.as_dict(), status_code=STATUS.get(error.code, 409))

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    app.mount("/", mcp_app)  # last, because it catches every path not matched above. Serves /mcp.
    return app


app = create_app()
