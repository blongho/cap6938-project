# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
from pathlib import Path

import pytest

from nutricart.config import load_settings
from nutricart.domain.errors import ConfigError
from tests.conftest import PROJECT_ROOT

FAKE_GROQ = "gsk_test_value_not_a_real_key_0001"
FAKE_FDC = "fdc-test-value-not-a-real-key-0001"


def test_without_keys_the_live_default_falls_back_to_offline(config_root: Path) -> None:
    settings = load_settings(root=config_root, use_env_file=False)
    assert settings.mode == "offline"
    assert settings.cache.policy == "read_only"
    assert settings.required_secrets == frozenset()
    assert settings.fallback is not None
    assert settings.fallback.requested == "live"
    assert settings.fallback.missing == ("FDC_API_KEY", "GROQ_API_KEY")
    assert settings.retry.max_attempts == 3
    assert settings.api.host == "127.0.0.1"


def test_with_keys_the_default_is_live(config_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROQ_API_KEY", FAKE_GROQ)
    monkeypatch.setenv("FDC_API_KEY", FAKE_FDC)
    settings = load_settings(root=config_root, use_env_file=False)
    assert settings.mode == "live"
    assert settings.cache.policy == "off"
    assert settings.fallback is None


@pytest.mark.parametrize("source", ["argument", "environment", "dotenv"])
def test_an_explicit_mode_never_falls_back(
    config_root: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    if source == "environment":
        monkeypatch.setenv("NUTRICART_MODE", "live")
    if source == "dotenv":
        (config_root / ".env").write_text("NUTRICART_MODE=live\n", encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_settings(
            root=config_root, mode="live" if source == "argument" else None, use_env_file=True
        )
    assert "GROQ_API_KEY" in str(caught.value.errors)


def test_live_mode_cannot_use_a_read_only_cache(
    config_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", FAKE_GROQ)
    monkeypatch.setenv("FDC_API_KEY", FAKE_FDC)
    monkeypatch.setenv("NUTRICART_CACHE__POLICY", "read_only")
    with pytest.raises(ConfigError) as caught:
        load_settings(root=config_root, use_env_file=False)
    assert "NUTRICART_CACHE__POLICY" in str(caught.value.errors)


def test_recording_needs_a_writable_cache(
    config_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUTRICART_CACHE__RECORD_FIXTURES", "true")
    with pytest.raises(ConfigError) as caught:
        load_settings(root=config_root, use_env_file=False)
    assert "record_fixtures" in str(caught.value.errors)


def test_the_configured_model_must_have_a_price(
    config_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUTRICART_LLM__MODEL", "some/unpriced-model")
    with pytest.raises(ConfigError) as caught:
        load_settings(root=config_root, use_env_file=False)
    assert "llm" in caught.value.errors


def test_environment_overrides_nested_values(
    config_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUTRICART_RETRY__MAX_ATTEMPTS", "5")
    monkeypatch.setenv("NUTRICART_RATE_LIMITS__LLM__BURST", "9")
    monkeypatch.setenv("NUTRICART_API__CORS_ORIGINS", '["https://demo.example"]')
    settings = load_settings(root=config_root, use_env_file=False)
    assert settings.retry.max_attempts == 5
    assert settings.rate_limits.llm.burst == 9
    assert settings.rate_limits.llm.rate_per_s == 0.5
    assert settings.api.cors_origins == ("https://demo.example",)


def test_mode_selects_the_profile(config_root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NUTRICART_MODE", "cached")
    monkeypatch.setenv("GROQ_API_KEY", FAKE_GROQ)
    monkeypatch.setenv("FDC_API_KEY", FAKE_FDC)
    settings = load_settings(root=config_root, use_env_file=False)
    assert settings.mode == "cached"
    assert settings.cache.policy == "read_write"
    groq = settings.secret("GROQ_API_KEY")
    assert groq is not None
    assert groq.get_secret_value() == FAKE_GROQ
    assert FAKE_GROQ not in repr(settings)
    assert set(settings.secret_values()) == {FAKE_GROQ, FAKE_FDC}


def test_explicit_mode_beats_the_environment(
    config_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUTRICART_MODE", "live")
    assert load_settings(root=config_root, mode="offline", use_env_file=False).mode == "offline"


def test_missing_secrets_fail_fast_naming_variables_not_values(
    config_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FDC_API_KEY", FAKE_FDC)
    with pytest.raises(ConfigError) as caught:
        load_settings(root=config_root, mode="live", use_env_file=False)
    rendered = f"{caught.value.message} {caught.value.errors}"
    assert "GROQ_API_KEY" in rendered
    assert "FDC_API_KEY" not in rendered
    assert FAKE_FDC not in rendered
    assert caught.value.__cause__ is None


@pytest.mark.parametrize("placeholder", ["", "changeme", "  Replace-Me  "])
def test_placeholder_secrets_count_as_missing(
    config_root: Path, monkeypatch: pytest.MonkeyPatch, placeholder: str
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", placeholder)
    monkeypatch.setenv("FDC_API_KEY", FAKE_FDC)
    with pytest.raises(ConfigError, match="invalid"):
        load_settings(root=config_root, mode="live", use_env_file=False)


def test_override_files_merge_over_the_profile(config_root: Path, tmp_path: Path) -> None:
    ablation = tmp_path / "ablation.yaml"
    ablation.write_text("retry:\n  max_attempts: 1\n", encoding="utf-8")
    settings = load_settings(root=config_root, overrides=[ablation], use_env_file=False)
    assert settings.retry.max_attempts == 1
    assert settings.retry.max_delay_s == 8.0


def test_forced_files_beat_the_environment_and_overrides_do_not(
    config_root: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUTRICART_FAULTS__ENABLED", "false")
    toggle = tmp_path / "toggle.yaml"
    toggle.write_text("faults:\n  enabled: true\n", encoding="utf-8")
    overridden = load_settings(root=config_root, overrides=[toggle], use_env_file=False)
    forced = load_settings(root=config_root, forced=[toggle], use_env_file=False)
    assert overridden.faults.enabled is False
    assert forced.faults.enabled is True


def test_the_demo_fault_file_scripts_a_recovery() -> None:
    base = load_settings(root=PROJECT_ROOT, use_env_file=False)
    demo = load_settings(
        root=PROJECT_ROOT, forced=[base.resolve(base.ui.fault_config)], use_env_file=False
    )
    assert demo.faults.enabled
    # Every scripted fault must leave an attempt to recover with.
    assert len(demo.faults.script) < demo.retry.max_attempts


@pytest.mark.parametrize(
    ("content", "field"),
    [
        ("retry:\n  max_attempt: 1\n", "retry.max_attempt"),
        ("GROQ_API_KEY: inline\n", "GROQ_API_KEY"),
        ("groq_api_key: inline\n", "groq_api_key"),
        ("faults:\n  p_timeout: 0.6\n  p_malformed: 0.6\n", "faults"),
        ("- a list\n", "ablation.yaml"),
        ("retry: [unclosed\n", "ablation.yaml"),
    ],
)
def test_bad_override_files_are_rejected(
    config_root: Path, tmp_path: Path, content: str, field: str
) -> None:
    ablation = tmp_path / "ablation.yaml"
    ablation.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError) as caught:
        load_settings(root=config_root, overrides=[ablation], use_env_file=False)
    assert field in caught.value.errors
    assert "inline" not in str(caught.value.errors)


@pytest.mark.parametrize("mode", ["../../etc", "production"])
def test_unknown_mode_is_rejected_before_any_path_is_built(
    config_root: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("NUTRICART_MODE", mode)
    with pytest.raises(ConfigError) as caught:
        load_settings(root=config_root, use_env_file=False)
    assert "mode" in caught.value.errors


def test_offline_mode_cannot_write_to_the_cache(
    config_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUTRICART_CACHE__POLICY", "read_write")
    with pytest.raises(ConfigError, match="invalid") as caught:
        load_settings(root=config_root, use_env_file=False)
    assert "read_only" in str(caught.value.errors)


def test_missing_profile_is_reported(config_root: Path) -> None:
    (config_root / "config" / "profiles" / "live.yaml").unlink()
    with pytest.raises(ConfigError) as caught:
        load_settings(root=config_root, mode="live", use_env_file=False)
    assert any("live.yaml" in key for key in caught.value.errors)


def test_dotenv_sits_below_the_process_environment(
    config_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (config_root / ".env").write_text(
        "NUTRICART_SEED=7\nNUTRICART_RETRY__MAX_ATTEMPTS=4\n", encoding="utf-8"
    )
    monkeypatch.setenv("NUTRICART_RETRY__MAX_ATTEMPTS", "2")
    settings = load_settings(root=config_root)
    assert settings.seed == 7
    assert settings.retry.max_attempts == 2
    assert load_settings(root=config_root, use_env_file=False).seed == 20261017


def test_root_comes_from_the_environment(
    config_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUTRICART_ROOT", str(config_root))
    settings = load_settings(use_env_file=False)
    assert settings.root == config_root.resolve()
    assert settings.resolve(Path("eval/traces")) == config_root.resolve() / "eval" / "traces"
    absolute = config_root / "elsewhere"
    assert settings.resolve(absolute) == absolute


def test_retry_ceiling_must_cover_the_base(
    config_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NUTRICART_RETRY__MAX_DELAY_S", "0.1")
    with pytest.raises(ConfigError) as caught:
        load_settings(root=config_root, use_env_file=False)
    assert "retry" in caught.value.errors


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        (
            "NUTRICART_NUTRITION__SLOT_ENERGY_SHARES",
            '{"breakfast": 0.5, "lunch": 0.5, "dinner": 0.5, "snack": 0.1}',
        ),
        ("NUTRICART_NUTRITION__SLOT_ENERGY_SHARES", '{"breakfast": 0.5, "dinner": 0.5}'),
        (
            "NUTRICART_NUTRITION__SERVING_KCAL",
            '{"breakfast": [900, 150], "lunch": [1, 2], "dinner": [1, 2], "snack": [1, 2]}',
        ),
        ("NUTRICART_NUTRITION__DATA_TYPES", "[]"),
    ],
)
def test_nutrition_settings_must_be_consistent(
    config_root: Path, monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    monkeypatch.setenv(variable, value)
    with pytest.raises(ConfigError) as caught:
        load_settings(root=config_root, use_env_file=False)
    assert any(key.startswith("nutrition") for key in caught.value.errors)
