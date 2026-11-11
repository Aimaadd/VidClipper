"""Clip files served from local disk: playback, downloads, seeking, and
refusing anything outside the clips/{uuid}.(mp4|jpg) shape."""

import uuid

import pytest

from app import storage


@pytest.fixture()
def clip_file(media_dir):
    clip_id = str(uuid.uuid4())
    path = media_dir / "clips" / f"{clip_id}.mp4"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"0123456789")
    return clip_id


def test_serves_the_clip_inline(client, clip_file):
    resp = client.get(f"/media/clips/{clip_file}.mp4")
    assert resp.status_code == 200
    assert resp.content == b"0123456789"
    assert resp.headers["content-type"] == "video/mp4"
    assert "attachment" not in resp.headers.get("content-disposition", "")
    assert "immutable" in resp.headers["cache-control"]


def test_download_flag_sends_an_attachment(client, clip_file):
    resp = client.get(f"/media/clips/{clip_file}.mp4?download=1")
    assert resp.headers["content-disposition"].startswith("attachment;")
    assert f"vidclipper-{clip_file}.mp4" in resp.headers["content-disposition"]


def test_range_requests_let_the_player_seek(client, clip_file):
    resp = client.get(f"/media/clips/{clip_file}.mp4", headers={"Range": "bytes=2-5"})
    assert resp.status_code == 206
    assert resp.content == b"2345"


@pytest.mark.parametrize(
    "name",
    ["missing.mp4", f"{uuid.uuid4()}.mp4", f"{uuid.uuid4()}.exe", "..%2F..%2Fetc%2Fpasswd"],
)
def test_unknown_or_malformed_names_are_404(client, name):
    assert client.get(f"/media/clips/{name}").status_code == 404


@pytest.mark.parametrize("key", ["../secret.mp4", "clips/../../x.mp4", "/etc/passwd", "clips/a.mp4"])
def test_storage_rejects_keys_outside_the_clip_shape(key):
    with pytest.raises(storage.InvalidKeyError):
        storage.path_for(key)


def test_save_is_atomic_and_overwrites(media_dir, tmp_path):
    key = storage.clip_key(str(uuid.uuid4()))
    src = tmp_path / "out.mp4"
    src.write_bytes(b"first")
    storage.save(src, key)
    src.write_bytes(b"second")
    storage.save(src, key)
    assert storage.path_for(key).read_bytes() == b"second"
    assert not list(storage.path_for(key).parent.glob(".*partial"))


def test_public_media_url_prefers_the_dedicated_base(monkeypatch):
    from app.config import get_settings

    key = storage.clip_key(str(uuid.uuid4()))
    assert storage.public_media_url(key) == f"http://localhost:8000/media/{key}"
    monkeypatch.setattr(get_settings(), "media_public_url", "https://box.example.ts.net:8443/")
    assert storage.public_media_url(key) == f"https://box.example.ts.net:8443/media/{key}"
    # Links shown in the app keep using the private address.
    assert storage.media_url(key).startswith("http://localhost:8000/")
    assert storage.public_media_url(None) is None


def test_head_reports_the_file_without_a_body(client, clip_file):
    resp = client.head(f"/media/clips/{clip_file}.mp4")
    assert resp.status_code == 200
    assert resp.headers["content-length"] == "10"
    assert resp.content == b""
