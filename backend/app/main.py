import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import get_settings
from app.routes import clips, videos

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    if not get_settings().clerk_issuer:
        logger.warning(
            "Auth disabled — all requests anonymous. "
            "Set CLERK_ISSUER to enable JWT verification; "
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

app.include_router(videos.router)
app.include_router(clips.router)


@app.get("/healthz")
def healthz() -> dict:
    return {"status": "ok"}
