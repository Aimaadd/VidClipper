"""Serve finished clips and thumbnails from local disk (range requests
included, so the browser player can seek)."""

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app import storage

router = APIRouter(tags=["media"])

# Files are named by job id and never rewritten.
_CACHE_CONTROL = "public, max-age=31536000, immutable"


# HEAD too: platforms that fetch the clip themselves (Instagram) may probe
# it before downloading.
@router.api_route("/media/clips/{name}", methods=["GET", "HEAD"])
def get_media(name: str, download: bool = False) -> FileResponse:
    key = f"clips/{name}"
    try:
        path = storage.path_for(key)
    except storage.InvalidKeyError as exc:
        raise HTTPException(status_code=404, detail="Not found") from exc
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Not found")
    extension = name.rsplit(".", 1)[1]
    return FileResponse(
        path,
        media_type=storage.MEDIA_TYPES[extension],
        # Same-origin download attributes don't apply (the frontend is on
        # another port), so the attachment disposition makes Download work.
        filename=f"vidclipper-{name}" if download else None,
        content_disposition_type="attachment" if download else "inline",
        headers={"Cache-Control": _CACHE_CONTROL},
    )
