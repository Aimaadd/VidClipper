"""Resolve-side command construction for environment-driven yt-dlp args
(P0-6): PO token provider extractor-args and the operator escape hatch, plus
unit coverage of Settings.ytdlp_runtime_args itself."""

import json
from types import SimpleNamespace

import pytest

from app import ytdlp
from app.config import Settings
from app.ytdlp import fetch_metadata

URL = "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
POT_URL = "http://pot-provider:4416"
POT_EXTRACTOR_ARG = f"youtubepot-bgutilhttp:base_url={POT_URL}"

METADATA = {"id": "dQw4w9WgXcQ", "title": "t", "duration": 212.0}


def make_settings(**kwargs) -> Settings:
    """Explicit None defaults shield tests from a developer's real env/.env."""
    return Settings(
        _env_file=None,
        pot_provider_url=kwargs.pop("pot_provider_url", None),
        ytdlp_extra_args=kwargs.pop("ytdlp_extra_args", None),
        **kwargs,
    )


@pytest.fixture()
def run_calls(monkeypatch):
    """Capture the argv fetch_metadata passes to subprocess.run."""
    calls: list[list[str]] = []

    def fake_run(cmd, capture_output, text, timeout):
        calls.append(list(cmd))
        return SimpleNamespace(returncode=0, stdout=json.dumps(METADATA), stderr="")

    monkeypatch.setattr(ytdlp.subprocess, "run", fake_run)
    return calls


def set_settings(monkeypatch, settings: Settings) -> None:
    # get_settings is lru_cached; swap the module-level name instead of
    # poking the cache (same pattern as test_auth.py).
    monkeypatch.setattr(ytdlp, "get_settings", lambda: settings)


# ---------------------------------------------------------------------------
# fetch_metadata command construction
# ---------------------------------------------------------------------------


def test_pot_provider_url_adds_extractor_args_before_url(monkeypatch, run_calls):
    set_settings(monkeypatch, make_settings(pot_provider_url=POT_URL))

    assert fetch_metadata(URL) == METADATA

    (cmd,) = run_calls
    ext_idx = cmd.index("--extractor-args")
    assert cmd[ext_idx + 1] == POT_EXTRACTOR_ARG
    # The user URL stays last, behind the `--` end-of-options separator.
    assert cmd[-2:] == ["--", URL]
    assert ext_idx < cmd.index("--")


def test_unset_pot_provider_url_leaves_command_unchanged(monkeypatch, run_calls):
    set_settings(monkeypatch, make_settings())

    fetch_metadata(URL)

    (cmd,) = run_calls
    assert "--extractor-args" not in cmd
    assert cmd[-2:] == ["--", URL]


def test_extra_args_are_shell_lexed_and_precede_url(monkeypatch, run_calls):
    set_settings(
        monkeypatch,
        make_settings(
            ytdlp_extra_args=(
                '--proxy http://proxy.internal:8080 '
                '--extractor-args "youtube:player_client=default,-tv"'
            )
        ),
    )

    fetch_metadata(URL)

    (cmd,) = run_calls
    assert cmd[cmd.index("--proxy") + 1] == "http://proxy.internal:8080"
    # shlex strips the quotes; the quoted value is a single argv element.
    assert cmd[cmd.index("--extractor-args") + 1] == "youtube:player_client=default,-tv"
    assert cmd[-2:] == ["--", URL]


def test_pot_and_extra_args_combined(monkeypatch, run_calls):
    set_settings(
        monkeypatch,
        make_settings(
            pot_provider_url=POT_URL,
            ytdlp_extra_args="--proxy http://proxy.internal:8080",
        ),
    )

    fetch_metadata(URL)

    (cmd,) = run_calls
    ext_values = [cmd[i + 1] for i, a in enumerate(cmd) if a == "--extractor-args"]
    assert POT_EXTRACTOR_ARG in ext_values
    assert "--proxy" in cmd
    assert cmd[-2:] == ["--", URL]


# ---------------------------------------------------------------------------
# Settings.ytdlp_runtime_args (shared by resolve and worker)
# ---------------------------------------------------------------------------


def test_runtime_args_default_to_empty():
    assert make_settings().ytdlp_runtime_args() == []


def test_runtime_args_pot_only():
    assert make_settings(pot_provider_url=POT_URL).ytdlp_runtime_args() == [
        "--extractor-args",
        POT_EXTRACTOR_ARG,
    ]


def test_runtime_args_lexes_quotes_and_orders_pot_first():
    settings = make_settings(
        pot_provider_url=POT_URL,
        ytdlp_extra_args='--extractor-args "youtube:player_client=default,-tv"',
    )
    assert settings.ytdlp_runtime_args() == [
        "--extractor-args",
        POT_EXTRACTOR_ARG,
        "--extractor-args",
        "youtube:player_client=default,-tv",
    ]


def test_runtime_args_empty_string_extra_args_is_noop():
    assert make_settings(ytdlp_extra_args="").ytdlp_runtime_args() == []
