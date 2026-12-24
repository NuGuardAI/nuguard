"""Repository tokens reach git through a scoped credential helper, never the URL.

Uses a real ``git`` against a local smart-HTTP server with basic auth, so the
credential-helper path runs end to end. The token must never reach argv, the
clone URL, ``.git/config`` or exception text, must not be offered to a host it
was not given for, and cloning without a token must be unchanged.
"""

from __future__ import annotations

import base64
import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from nuguard.sbom.extractor import AiSbomExtractor
from nuguard.sbom.extractor.git_auth import (
    TOKEN_ENV,
    USERNAME_ENV,
    credential_scope,
    git_auth_args,
    git_auth_env,
    split_url_credentials,
    usable_token,
)
from nuguard.sbom.public_api import SbomGenerateRequest, generate_sbom
from tests.git_http_server import GitHttpServer, RedirectServer, make_bare_repo

TOKEN = "github_pat_TESTTOKEN_0123456789abcdefghijklmnopqrstuv"
APP = {
    "app.py": "from openai import OpenAI\n\nclient = OpenAI()\n\n"
    "def ask(q):\n    return client.chat.completions.create(model='gpt-4o', "
    "messages=[{'role': 'user', 'content': q}])\n",
    "requirements.txt": "openai==1.40.0\n",
}

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


@pytest.fixture()
def private_repo(tmp_path: Path):
    root, sha = make_bare_repo(tmp_path, "agent", APP)
    with GitHttpServer(root, TOKEN) as server:
        yield server, server.url("agent"), sha


def _with_userinfo(url: str, userinfo: str) -> str:
    scheme, rest = url.split("://", 1)
    return f"{scheme}://{userinfo}@{rest}"


def _spy_git_calls():
    """Record (argv, env) of every git call except the test server's own."""
    real_run = subprocess.run
    calls: list[tuple[list[str], dict[str, str] | None]] = []

    def spy(cmd, *args, **kwargs):
        if "http-backend" not in cmd:
            calls.append((list(cmd), kwargs.get("env")))
        return real_run(cmd, *args, **kwargs)

    return calls, spy


def _assert_token_absent(calls, dest: Path) -> None:
    assert calls
    for argv, _env in calls:
        assert not any(TOKEN in part for part in argv), argv
    assert TOKEN not in (dest / ".git" / "config").read_text()


# ── URL credential handling ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/o/r", ("https://github.com/o/r", None, None)),
        ("https://tok123@github.com/o/r", ("https://github.com/o/r", None, "tok123")),
        (
            "https://x-access-token:tok123@github.com/o/r",
            ("https://github.com/o/r", "x-access-token", "tok123"),
        ),
        (
            "https://oauth2:tok%40x@gitlab.example.com:8443/o/r.git",
            ("https://gitlab.example.com:8443/o/r.git", "oauth2", "tok@x"),
        ),
        ("https://git@github.com/o/r", ("https://git@github.com/o/r", None, None)),
        ("ssh://git@github.com/o/r", ("ssh://git@github.com/o/r", None, None)),
    ],
)
def test_split_url_credentials(url: str, expected: tuple) -> None:
    assert split_url_credentials(url) == expected


def test_no_token_means_no_git_options_and_inherited_env() -> None:
    assert git_auth_args("https://github.com/o/r", None) == []
    assert git_auth_env(None) is None


def test_helper_is_scoped_to_the_clone_host_and_redirects_are_off() -> None:
    args = git_auth_args("https://github.com:8443/o/r", TOKEN)
    assert TOKEN not in " ".join(args)
    assert credential_scope("https://github.com:8443/o/r") == "https://github.com:8443"
    pairs = dict(args[i + 1].split("=", 1) for i in range(0, len(args), 2))
    assert pairs["credential.helper"] == ""  # inherited helpers reset
    assert "credential.https://github.com:8443.helper" in pairs
    assert pairs["http.followRedirects"] == "false"
    env = git_auth_env(TOKEN, "oauth2")
    assert env is not None and env[TOKEN_ENV] == TOKEN and env[USERNAME_ENV] == "oauth2"


# ── real clones ──────────────────────────────────────────────────────────────


@needs_git
def test_token_argument_clones_without_exposing_the_token(private_repo, tmp_path: Path) -> None:
    server, url, _ = private_repo
    dest = tmp_path / "out"
    calls, spy = _spy_git_calls()
    with patch("nuguard.sbom.extractor.core.subprocess.run", side_effect=spy):
        AiSbomExtractor._clone_repo(url, None, dest, token=TOKEN)
    assert (dest / "app.py").exists()
    assert any(h.startswith("Basic ") for h in server.auth_headers)
    _assert_token_absent(calls, dest)
    assert all(env and env.get(TOKEN_ENV) == TOKEN for _argv, env in calls)


@needs_git
@pytest.mark.parametrize("userinfo", [TOKEN, f"x-access-token:{TOKEN}"])
def test_token_embedded_in_url_takes_the_same_path(private_repo, tmp_path: Path, userinfo) -> None:
    """``https://<token>@host/...`` with no separate token: the token is taken
    out of the URL and handed to the credential helper."""
    _, url, _ = private_repo
    dest = tmp_path / "out"
    calls, spy = _spy_git_calls()
    with patch("nuguard.sbom.extractor.core.subprocess.run", side_effect=spy):
        AiSbomExtractor._clone_repo(_with_userinfo(url, userinfo), None, dest)
    assert (dest / "app.py").exists()
    _assert_token_absent(calls, dest)
    assert url in (dest / ".git" / "config").read_text()


@needs_git
def test_wrong_token_error_is_redacted(private_repo, tmp_path: Path) -> None:
    _, url, _ = private_repo
    wrong = "github_pat_WRONG_abcdefghijklmnopqrstuvwxyz012345"
    with pytest.raises(RuntimeError) as exc:
        AiSbomExtractor._clone_repo(_with_userinfo(url, wrong), None, tmp_path / "out")
    assert wrong not in str(exc.value)
    assert exc.value.__cause__ is None  # no CalledProcessError carrying raw stderr


@needs_git
def test_token_is_not_sent_across_a_redirect(private_repo, tmp_path: Path) -> None:
    """A redirect to another host must not receive the token: git does not
    follow it, and the helper only answers for the host it was given."""
    server, url, _ = private_repo
    real_base = url.rsplit("/", 1)[0]
    with RedirectServer(real_base) as redirect:
        with pytest.raises(RuntimeError) as exc:
            AiSbomExtractor._clone_repo(redirect.url("agent"), None, tmp_path / "out", token=TOKEN)
    assert TOKEN not in str(exc.value)
    encoded = base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    assert not any(encoded in h for h in server.auth_headers + redirect.auth_headers)
    assert server.auth_headers == []  # the real host was never contacted


@needs_git
def test_clone_without_token_is_unchanged(
    private_repo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No token: no credential options, no environment override."""
    _, url, _ = private_repo
    # The clone inherits this environment, so stop an IDE askpass or a terminal
    # prompt from blocking it when the server asks for a password.
    monkeypatch.delenv("GIT_ASKPASS", raising=False)
    monkeypatch.delenv("SSH_ASKPASS", raising=False)
    monkeypatch.setenv("GIT_TERMINAL_PROMPT", "0")
    calls, spy = _spy_git_calls()
    with patch("nuguard.sbom.extractor.core.subprocess.run", side_effect=spy):
        with pytest.raises(RuntimeError):
            AiSbomExtractor._clone_repo(url, None, tmp_path / "out")
    argv, env = calls[0]
    assert argv[:2] == ["git", "clone"]
    assert env is None


@needs_git
@pytest.mark.asyncio
async def test_generate_sbom_with_repo_token(private_repo) -> None:
    _, url, _ = private_repo
    result = await generate_sbom(
        SbomGenerateRequest(repo_url=url, repo_ref="main", repo_token=TOKEN)
    )
    assert result.node_count > 0
    assert TOKEN not in result.model_dump_json()


def test_repo_token_requires_repo_url(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="repo_token requires repo_url"):
        SbomGenerateRequest(source_path=str(tmp_path), repo_token=TOKEN)


# ── CLI entry points pass the token separately ───────────────────────────────


def test_sbom_generate_passes_token_separately() -> None:
    from nuguard.cli.commands.sbom import _clone_and_extract

    extractor = MagicMock()
    _clone_and_extract(
        extractor=extractor,
        from_repo="https://github.com/org/repo",
        clone_url="https://github.com/org/repo",
        ref=None,
        cfg_source_ref=None,
        config=MagicMock(),
        token=TOKEN,
    )
    args, kwargs = extractor.extract_from_repo.call_args
    assert args[0] == "https://github.com/org/repo"
    assert kwargs["token"] == TOKEN


def test_analyze_clone_passes_token_separately(monkeypatch: pytest.MonkeyPatch) -> None:
    from nuguard.cli.commands import analyze

    monkeypatch.setenv("GH_TOKEN", TOKEN)
    seen: dict = {}

    def fake_resolve_and_clone(url, ref, dest, *, clone_plain, token=None):
        seen.update(url=url, token=token, plain=clone_plain)
        raise RuntimeError("stop")

    monkeypatch.setattr(
        "nuguard.sbom.extractor.github_clone.resolve_and_clone", fake_resolve_and_clone
    )
    assert analyze._clone_remote_source_for_analysis("https://github.com/org/repo", None) is None
    assert seen["url"] == "https://github.com/org/repo"
    assert seen["token"] == TOKEN
    assert seen["plain"].keywords == {"token": TOKEN}


def test_subfolder_clone_authenticates_every_git_call(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The sparse subfolder clone fetches lazily (``--filter=blob:none``), so
    every git call after ``remote add`` must carry the scoped credentials."""
    from nuguard.sbom.extractor import github_clone

    calls: list[dict] = []

    def fake_run_git(args, *, cwd, timeout, input_data=None, auth_args=None, env=None):
        calls.append({"args": args, "auth_args": auth_args or [], "env": env})
        if args[:2] == ["rev-parse", "FETCH_HEAD"]:
            return subprocess.CompletedProcess(args, 0, stdout=b"a" * 40, stderr=b"")
        if args[:1] == ["checkout"]:
            (cwd / "svc").mkdir(parents=True, exist_ok=True)
        return subprocess.CompletedProcess(args, 0, stdout=b"", stderr=b"")

    monkeypatch.setattr(github_clone, "_run_git", fake_run_git)
    monkeypatch.setattr(
        github_clone,
        "_fetch_tree_manifest",
        lambda *a, **k: [{"path": "svc/app.py", "type": "blob", "size": 10}],
    )
    github_clone.clone_github_subfolder(
        f"https://x-access-token:{TOKEN}@github.com/org/repo", "main", "svc", tmp_path / "d"
    )
    assert calls
    for call in calls:
        assert not any(TOKEN in a for a in call["args"] + call["auth_args"])
        assert "credential.https://github.com.helper" in " ".join(call["auth_args"])
        assert call["env"][TOKEN_ENV] == TOKEN
    remote_add = next(c for c in calls if c["args"][:2] == ["remote", "add"])
    assert remote_add["args"][-1] == "https://github.com/org/repo"


@needs_git
@pytest.mark.parametrize("token", [r"a\nb\tc\\d", "-n", "%s $HOME `id` 'q' \"q\""])
def test_helper_returns_token_verbatim(token: str) -> None:
    url = "https://example.invalid/org/repo.git"
    result = subprocess.run(
        ["git", *git_auth_args(url, token), "credential", "fill"],
        input=b"protocol=https\nhost=example.invalid\n\n",
        env=git_auth_env(token),
        capture_output=True,
        check=True,
    )
    assert f"password={token}" in result.stdout.decode().splitlines()


@pytest.mark.parametrize("bad", ["abc\ndef", "abc\r", "abc\0def"])
def test_credentials_with_control_characters_are_rejected(bad: str) -> None:
    url = "https://example.invalid/org/repo.git"
    for token, username in ((bad, None), (TOKEN, bad)):
        with pytest.raises(ValueError, match="newline or NUL") as exc:
            usable_token(url, token, username)
        assert bad not in str(exc.value)


def test_token_is_not_passed_to_non_http_clone(tmp_path: Path) -> None:
    with patch("nuguard.sbom.extractor.core.subprocess.run") as run:
        run.return_value = MagicMock(stderr=b"")
        AiSbomExtractor._clone_repo(
            "git@example.invalid:org/repo.git", None, tmp_path / "out", token=TOKEN
        )
    assert run.call_args.args[0][:2] == ["git", "clone"]
    assert "env" not in run.call_args.kwargs
