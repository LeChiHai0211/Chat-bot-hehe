"""Unit, health, and deployment-contract tests for Litestream + Cloudflare R2 persistence."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.config import Settings
from app.main import create_app

REPO_ROOT = Path(__file__).resolve().parent.parent

EXPECTED_STATUS_KEYS = {
    "enabled_mode",
    "configured",
    "active",
    "bucket_configured",
    "endpoint_configured",
    "region",
    "path",
    "sync_interval",
}


def _make_settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)


def _parse_render_env_vars(render_yaml_text: str) -> dict[str, dict[str, str]]:
    """Parse envVars list entries from render.yaml without requiring PyYAML."""
    entries: dict[str, dict[str, str]] = {}
    current_key: str | None = None
    in_env_vars = False
    for raw_line in render_yaml_text.splitlines():
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped == "envVars:":
            in_env_vars = True
            continue
        if not in_env_vars:
            continue
        key_match = re.match(r"-\s*key:\s*(\S+)\s*$", stripped)
        if key_match:
            current_key = key_match.group(1)
            entries[current_key] = {}
            continue
        if current_key is not None and ":" in stripped:
            field, value = stripped.split(":", 1)
            entries[current_key][field.strip()] = value.strip().strip('"').strip("'")
    return entries


def test_litestream_settings_defaults():
    settings = _make_settings()
    assert settings.litestream_enabled == "auto"
    assert settings.litestream_bucket == ""
    assert settings.litestream_endpoint == ""
    assert settings.r2_account_id == ""
    assert settings.litestream_region == "auto"
    assert settings.litestream_path == "chatbot.db"
    assert settings.litestream_access_key_id == ""
    assert settings.litestream_secret_access_key == ""
    assert settings.litestream_sync_interval == "1s"
    assert settings.litestream_active is False
    assert settings.resolved_litestream_endpoint() == ""
    assert settings.litestream_configured() is False


@pytest.mark.parametrize(
    ("raw_value", "expected"),
    [
        (True, "true"),
        (False, "false"),
        ("true", "true"),
        ("TRUE", "true"),
        ("1", "true"),
        ("yes", "true"),
        ("On", "true"),
        ("false", "false"),
        ("FALSE", "false"),
        ("0", "false"),
        ("no", "false"),
        ("Off", "false"),
        ("", "auto"),
        ("  auto  ", "auto"),
        ("AUTO", "auto"),
        (None, "auto"),
    ],
)
def test_litestream_enabled_normalization(raw_value, expected):
    settings = _make_settings(litestream_enabled=raw_value)
    assert settings.litestream_enabled == expected


@pytest.mark.parametrize("invalid_value", ["maybe", "enabled", "2", "disabled"])
def test_litestream_enabled_invalid_raises(invalid_value):
    with pytest.raises(ValidationError):
        _make_settings(litestream_enabled=invalid_value)


def test_resolved_litestream_endpoint_and_precedence():
    assert _make_settings().resolved_litestream_endpoint() == ""
    assert (
        _make_settings(r2_account_id="  acct123456  ").resolved_litestream_endpoint()
        == "https://acct123456.r2.cloudflarestorage.com"
    )
    assert (
        _make_settings(
            r2_account_id="acct123456",
            litestream_endpoint="  https://s3.custom.example.com  ",
        ).resolved_litestream_endpoint()
        == "https://s3.custom.example.com"
    )


def test_litestream_configured_logic():
    base = {
        "litestream_bucket": "my-bucket",
        "r2_account_id": "acct123",
        "litestream_access_key_id": "ak-123",
        "litestream_secret_access_key": "sk-123",
    }
    assert _make_settings(**base).litestream_configured() is True

    explicit_endpoint = dict(base)
    explicit_endpoint["r2_account_id"] = ""
    explicit_endpoint["litestream_endpoint"] = "https://s3.example.com"
    assert _make_settings(**explicit_endpoint).litestream_configured() is True

    for missing_field in (
        "litestream_bucket",
        "r2_account_id",
        "litestream_access_key_id",
        "litestream_secret_access_key",
    ):
        incomplete = dict(base)
        incomplete[missing_field] = "   "
        assert _make_settings(**incomplete).litestream_configured() is False


def test_litestream_status_non_sensitive_and_defaults():
    secret_bucket = "super-private-bucket-name"
    secret_account = "9999abcdef00001111"
    secret_endpoint = "https://private-r2-endpoint.example.com"
    secret_key_id = "R2ACCESSKEYIDSECRET"
    secret_access_key = "R2SECRETACCESSKEYVALUE"

    settings = _make_settings(
        litestream_enabled="true",
        litestream_bucket=secret_bucket,
        r2_account_id=secret_account,
        litestream_endpoint=secret_endpoint,
        litestream_access_key_id=secret_key_id,
        litestream_secret_access_key=secret_access_key,
        litestream_region="   ",
        litestream_path="",
        litestream_sync_interval=" ",
        litestream_active=True,
    )
    status = settings.litestream_status()
    assert set(status.keys()) == EXPECTED_STATUS_KEYS
    assert status == {
        "enabled_mode": "true",
        "configured": True,
        "active": True,
        "bucket_configured": True,
        "endpoint_configured": True,
        "region": "auto",
        "path": "chatbot.db",
        "sync_interval": "1s",
    }

    serialized = json.dumps(status)
    for sensitive in (
        secret_bucket,
        secret_account,
        secret_endpoint,
        secret_key_id,
        secret_access_key,
    ):
        assert sensitive not in serialized


def test_health_ready_includes_litestream_without_failing_when_unconfigured(client):
    resp = client.get("/health/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ready"
    litestream = body["checks"]["litestream"]
    assert set(litestream.keys()) == EXPECTED_STATUS_KEYS
    assert litestream == {
        "enabled_mode": "auto",
        "configured": False,
        "active": False,
        "bucket_configured": False,
        "endpoint_configured": False,
        "region": "auto",
        "path": "chatbot.db",
        "sync_interval": "1s",
    }


def test_health_ready_does_not_leak_secrets_and_allows_disabled_mode(
    make_settings, fake_embeddings, fake_llm
):
    secret_bucket = "dt-prod-r2-bucket-xyz"
    secret_account = "acct-secret-xyz987"
    secret_endpoint = "https://acct-secret-xyz987.r2.cloudflarestorage.com"
    secret_key_id = "AKIA-TEST-SECRET-ID"
    secret_access_key = "SUPER-SECRET-KEY-987654"

    settings = make_settings(
        litestream_enabled="false",
        litestream_bucket=secret_bucket,
        r2_account_id=secret_account,
        litestream_endpoint=secret_endpoint,
        litestream_access_key_id=secret_key_id,
        litestream_secret_access_key=secret_access_key,
        litestream_region="auto",
        litestream_path="prod/chatbot.db",
        litestream_sync_interval="2s",
        litestream_active=True,
    )
    app = create_app(settings=settings, embeddings=fake_embeddings, llm=fake_llm)
    with TestClient(app) as test_client:
        resp = test_client.get("/health/ready")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ready"
        litestream = body["checks"]["litestream"]
        assert set(litestream.keys()) == EXPECTED_STATUS_KEYS
        assert litestream["enabled_mode"] == "false"
        assert litestream["configured"] is True
        assert litestream["active"] is True
        assert litestream["bucket_configured"] is True
        assert litestream["endpoint_configured"] is True
        assert litestream["path"] == "prod/chatbot.db"
        assert litestream["sync_interval"] == "2s"

        raw_body = resp.text
        for sensitive in (
            secret_bucket,
            secret_account,
            secret_endpoint,
            secret_key_id,
            secret_access_key,
        ):
            assert sensitive not in raw_body


def test_litestream_yml_contract():
    config_path = REPO_ROOT / "litestream.yml"
    assert config_path.is_file()
    raw = config_path.read_bytes()
    assert b"\r" not in raw
    text = raw.decode("utf-8")

    assert re.search(r"^\s*replica:\s*$", text, re.MULTILINE)
    assert not re.search(r"^\s*replicas:\s*$", text, re.MULTILINE)
    assert "force-path-style: true" in text
    assert "${" in text
    assert not re.search(r"\$\{[^}]+:-", text)


def test_docker_entrypoint_contract():
    entrypoint_path = REPO_ROOT / "scripts" / "docker-entrypoint.sh"
    assert entrypoint_path.is_file()
    raw = entrypoint_path.read_bytes()
    assert b"\r" not in raw
    text = raw.decode("utf-8")

    assert "-if-db-not-exists" in text
    assert "-if-replica-exists" in text
    assert "LITESTREAM_ACTIVE" in text
    assert "exec litestream replicate" in text


def test_dockerfile_contract():
    dockerfile_path = REPO_ROOT / "Dockerfile"
    assert dockerfile_path.is_file()
    text = dockerfile_path.read_text(encoding="utf-8")

    assert "litestream/litestream:0.5" in text
    assert r"\r" in text
    assert 'ENTRYPOINT ["/app/scripts/docker-entrypoint.sh"]' in text


def test_render_yaml_contract():
    render_path = REPO_ROOT / "render.yaml"
    assert render_path.is_file()
    env_vars = _parse_render_env_vars(render_path.read_text(encoding="utf-8"))

    expected_keys = {
        "LITESTREAM_ENABLED",
        "LITESTREAM_BUCKET",
        "LITESTREAM_ENDPOINT",
        "R2_ACCOUNT_ID",
        "LITESTREAM_REGION",
        "LITESTREAM_PATH",
        "LITESTREAM_ACCESS_KEY_ID",
        "LITESTREAM_SECRET_ACCESS_KEY",
        "LITESTREAM_SYNC_INTERVAL",
    }
    assert expected_keys.issubset(env_vars.keys())

    assert env_vars["LITESTREAM_ENABLED"].get("value") == "auto"
    assert env_vars["LITESTREAM_REGION"].get("value") == "auto"
    assert env_vars["LITESTREAM_PATH"].get("value") == "chatbot.db"
    assert env_vars["LITESTREAM_SYNC_INTERVAL"].get("value") == "1s"

    for secret_key in (
        "LITESTREAM_BUCKET",
        "LITESTREAM_ENDPOINT",
        "R2_ACCOUNT_ID",
        "LITESTREAM_ACCESS_KEY_ID",
        "LITESTREAM_SECRET_ACCESS_KEY",
    ):
        assert env_vars[secret_key].get("sync") == "false"
