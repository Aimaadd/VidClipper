import logging
import math
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.config import get_settings
from app.routes import clips, meta, publish, videos

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    if not get_settings().jwks_url():
        logger.warning(
            "Auth disabled — all requests anonymous. "
            "Set BETTER_AUTH_URL to enable session JWT verification; "
            "never run production in this state."
        )
    yield


app = FastAPI(title="VidClipper API", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in get_settings().cors_origins.split(",")],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.exception_handler(RequestValidationError)
async def validation_error_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    """Default 422 rendering echoes the offending input; non-finite floats
    (Infinity/NaN JSON tokens) are unserializable and would turn the clean
    422 into a 500. Stringify them."""
    errors = []
    for error in exc.errors():
        cleaned = dict(error)
        value = cleaned.get("input")
        if isinstance(value, float) and not math.isfinite(value):
            cleaned["input"] = str(value)
        errors.append(cleaned)
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(errors)})


app.include_router(videos.router)
app.include_router(clips.router)
app.include_router(publish.router)
app.include_router(meta.router)


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}
