"""Strict single-video URL validation table (P0-7a)."""

import pytest

from app.models import Platform
from app.ytdlp import UnsupportedUrlError, detect_platform, parse_video_url

ACCEPTED = [
    # YouTube watch pages, with www/m/query/case variants
    ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", Platform.youtube, "dQw4w9WgXcQ"),
    ("https://youtube.com/watch?v=dQw4w9WgXcQ", Platform.youtube, "dQw4w9WgXcQ"),
    ("https://m.youtube.com/watch?v=dQw4w9WgXcQ&t=42s", Platform.youtube, "dQw4w9WgXcQ"),
    ("https://www.youtube.com/watch?app=desktop&v=dQw4w9WgXcQ", Platform.youtube, "dQw4w9WgXcQ"),
    ("HTTPS://WWW.YOUTUBE.COM/watch?v=dQw4w9WgXcQ", Platform.youtube, "dQw4w9WgXcQ"),
    ("http://www.youtube.com/watch?v=dQw4w9WgXcQ#t=1m", Platform.youtube, "dQw4w9WgXcQ"),
    # youtu.be short links
    ("https://youtu.be/dQw4w9WgXcQ", Platform.youtube, "dQw4w9WgXcQ"),
    ("https://youtu.be/dQw4w9WgXcQ?t=30", Platform.youtube, "dQw4w9WgXcQ"),
    ("https://www.youtu.be/dQw4w9WgXcQ", Platform.youtube, "dQw4w9WgXcQ"),
    # Shorts
    ("https://www.youtube.com/shorts/abc-DEF_1234", Platform.youtube, "abc-DEF_1234"),
    ("https://youtube.com/shorts/abc-DEF_1234?feature=share", Platform.youtube, "abc-DEF_1234"),
    ("https://m.youtube.com/shorts/abc-DEF_1234/", Platform.youtube, "abc-DEF_1234"),
    # Livestream permalinks (past streams are clippable VODs)
    ("https://www.youtube.com/live/jfKfPfyJRdk", Platform.youtube, "jfKfPfyJRdk"),
    ("https://youtube.com/live/jfKfPfyJRdk?si=abc&t=120", Platform.youtube, "jfKfPfyJRdk"),
    # Twitch VODs
    ("https://www.twitch.tv/videos/2280161269", Platform.twitch, "2280161269"),
    ("https://twitch.tv/videos/2280161269", Platform.twitch, "2280161269"),
    ("https://m.twitch.tv/videos/2280161269?t=1h2m3s", Platform.twitch, "2280161269"),
    # Kick VODs (uuid or slug)
    (
        "https://kick.com/xqc/videos/9f2e6b3a-1c4d-4e5f-8a9b-0c1d2e3f4a5b",
        Platform.kick,
        "9f2e6b3a-1c4d-4e5f-8a9b-0c1d2e3f4a5b",
    ),
    ("https://www.kick.com/some_channel/videos/some-vod-slug-123", Platform.kick, "some-vod-slug-123"),
    ("https://kick.com/xqc/videos/abc123?t=10", Platform.kick, "abc123"),
]

REJECTED = [
    # YouTube non-video shapes
    "https://www.youtube.com/@SomeChannel",
    "https://www.youtube.com/playlist?list=PLabc123",
    "https://www.youtube.com/results?search_query=cats",
    "https://www.youtube.com/channel/UCabcdef123456",
    "https://www.youtube.com/c/SomeChannel",
    "https://www.youtube.com/@SomeChannel/live",  # channel live page, not a video id
    "https://www.youtube.com/",
    "https://www.youtube.com/watch?list=PLabc123",  # watch page without v=
    "https://youtu.be/",
    # Twitch: bare channel (live page) and clips
    "https://www.twitch.tv/somechannel",
    "https://twitch.tv/somechannel",
    "https://www.twitch.tv/somechannel/clips",
    "https://clips.twitch.tv/SomeClipSlug",
    "https://www.twitch.tv/videos/",
    "https://www.twitch.tv/videos/not-digits",
    # Kick: bare channel and clips
    "https://kick.com/somechannel",
    "https://kick.com/somechannel/clips/clip_123",
    "https://kick.com/somechannel/videos/",
    # Unsupported hosts / garbage
    "https://example.com/watch?v=dQw4w9WgXcQ",
    "https://vimeo.com/12345678",
    "https://evil.com/https://www.youtube.com/watch?v=dQw4w9WgXcQ",
    "ftp://youtube.com/watch?v=dQw4w9WgXcQ",
    "not a url at all",
]


@pytest.mark.parametrize("url,platform,video_id", ACCEPTED)
def test_accepted_urls(url, platform, video_id):
    assert parse_video_url(url) == (platform, video_id)
    assert detect_platform(url) == platform


@pytest.mark.parametrize("url", REJECTED)
def test_rejected_urls(url):
    with pytest.raises(UnsupportedUrlError):
        parse_video_url(url)


def test_supported_host_rejection_mentions_single_video():
    with pytest.raises(UnsupportedUrlError, match="single video"):
        parse_video_url("https://www.twitch.tv/somechannel")


def test_unknown_host_rejection_mentions_supported_platforms():
    with pytest.raises(UnsupportedUrlError, match="YouTube, Twitch and Kick"):
        parse_video_url("https://vimeo.com/12345678")
