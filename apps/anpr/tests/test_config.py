"""Tests for configuration loading, precedence, validation, and secret masking."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from anpr_core.config import ConfigError, load_config
from anpr_core.logging_setup import SecretRedactingFilter, redact_secrets, sanitize_url


def test_config_precedence_cli_over_env_over_yaml_over_defaults(tmp_path: Path) -> None:
    yaml_path = tmp_path / "cfg.yaml"
    yaml_path.write_text(
        """
camera:
  camera_id: "from-yaml"
  source: "yaml_video.mp4"
voter:
  min_votes: 5
  min_avg_confidence: 0.80
""",
        encoding="utf-8",
    )

    env = {
        "ANPR_CAMERA_ID": "from-env",
        "ANPR_SOURCE": "rtsp://u:p@host/stream",
        "ANPR__VOTER__MIN_VOTES": "4",
        "ANPR__VOTER__COOLDOWN_SECONDS": "120",
    }
    cli = {
        "camera": {"camera_id": "from-cli"},
        "voter": {"min_avg_confidence": 0.90},
    }

    cfg = load_config(config_path=yaml_path, cli_overrides=cli, environ=env)
    assert cfg.camera.camera_id == "from-cli"  # CLI beats env and YAML
    assert cfg.camera.source == "rtsp://u:p@host/stream"  # env beats YAML
    assert cfg.voter.min_votes == 4  # ANPR__SECTION__KEY beats YAML
    assert cfg.voter.cooldown_seconds == 120.0  # env beats default (60)
    assert cfg.voter.min_avg_confidence == 0.90  # CLI beats YAML


def test_config_fail_fast_errors(tmp_path: Path) -> None:
    missing = tmp_path / "does_not_exist.yaml"
    with pytest.raises(ConfigError, match="not found"):
        load_config(config_path=missing, environ={})

    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text("camera: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="Invalid YAML"):
        load_config(config_path=bad_yaml, environ={})

    unknown_key = tmp_path / "unknown.yaml"
    unknown_key.write_text("camera:\n  unknown_field: 123\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="validation failed"):
        load_config(config_path=unknown_key, environ={})

    # hash_plates=true without valid salt must fail validation
    with pytest.raises(ConfigError, match="hash_salt"):
        load_config(cli_overrides={"privacy": {"hash_plates": True, "hash_salt": "short"}}, environ={})

    # webhook enabled without http(s) URL must fail validation
    with pytest.raises(ConfigError, match="webhook.url"):
        load_config(cli_overrides={"sinks": {"webhook": {"enabled": True}}}, environ={})

    # partial custom OCR paths must fail
    with pytest.raises(ConfigError, match="ocr_config_path"):
        load_config(cli_overrides={"models": {"ocr_model_path": str(tmp_path / "m.onnx")}}, environ={})


def test_secret_masking_in_urls_logs_and_safe_dump() -> None:
    assert sanitize_url("rtsp://admin:SuperSecret123@10.0.0.5:554/h264") == "rtsp://***:***@10.0.0.5:554/h264"
    assert redact_secrets("Authorization: Bearer abc.def.ghi", ("mysecret",)) == "Authorization: Bearer ***"
    assert redact_secrets("token=mysecret here", ("mysecret",)) == "token=*** here"

    flt = SecretRedactingFilter(secrets=("SaltValue1234",))
    record = logging.LogRecord(
        "test",
        logging.INFO,
        __file__,
        1,
        "url=%s salt=SaltValue1234",
        ("rtsp://u:p@h/s",),
        None,
    )
    flt.filter(record)
    assert "p@" not in str(record.args)
    assert "SaltValue1234" not in record.msg

    cfg = load_config(
        cli_overrides={"privacy": {"hash_plates": True, "hash_salt": "TopSecretSalt99"}},
        environ={},
    )
    dumped = cfg.safe_dump()
    assert "TopSecretSalt99" not in str(dumped)
