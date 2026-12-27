from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.routes import router
from app.errors import AppError

STATUS = {
    "UNAUTHORIZED": 401,
    "LOGIN_FAILED": 401,
    "NOT_FOUND": 404,
    "INVALID_INPUT": 422,
    "RATE_LIMITED": 429,
}

app = FastAPI(title="Twiggy Genie")
app.include_router(router)


@app.exception_handler(AppError)
def app_error(_: Request, error: AppError) -> JSONResponse:
    return JSONResponse(error.as_dict(), status_code=STATUS.get(error.code, 409))


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
