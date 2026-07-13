"""Security regression tests for the authenticated localhost bridge."""

from __future__ import annotations

from fxhoudinimcp import security


def test_token_is_created_once(monkeypatch, tmp_path):
    path = tmp_path / "auth.token"
    monkeypatch.setenv("FXHOUDINIMCP_TOKEN_FILE", str(path))
    monkeypatch.delenv("FXHOUDINIMCP_TOKEN", raising=False)
    monkeypatch.setenv("FXHOUDINIMCP_AUTH", "1")

    first = security.load_or_create_token()
    second = security.load_or_create_token()

    assert first == second
    assert len(first) >= 48
    assert path.read_text(encoding="utf-8").strip() == first


def test_explicit_token_wins(monkeypatch, tmp_path):
    monkeypatch.setenv("FXHOUDINIMCP_TOKEN_FILE", str(tmp_path / "unused"))
    monkeypatch.setenv("FXHOUDINIMCP_TOKEN", "explicit-secret")
    monkeypatch.setenv("FXHOUDINIMCP_AUTH", "1")

    assert security.load_or_create_token() == "explicit-secret"


def test_auth_can_be_disabled(monkeypatch):
    monkeypatch.setenv("FXHOUDINIMCP_AUTH", "0")
    monkeypatch.delenv("FXHOUDINIMCP_TOKEN", raising=False)

    assert security.load_or_create_token() == ""
