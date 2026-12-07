from __future__ import annotations

import json
import os
import stat

from investos.config import settings
from investos.services.runtime_settings import RuntimeSettings, RuntimeSettingsStore
from tests.model_settings import nim_connection


def test_runtime_secrets_are_atomic_private_and_redacted(monkeypatch, tmp_path):
    runtime_path = tmp_path / "runtime_settings.json"
    monkeypatch.setattr(settings, "RUNTIME_SETTINGS_PATH", str(runtime_path))
    runtime = RuntimeSettings()
    llm_value = "test-key-placeholder"
    research_value = "test-research-key-placeholder"
    mail_value = "test-password-placeholder"
    runtime.llm.connections = [nim_connection(llm_value)]
    runtime.research.api_key = research_value
    runtime.gmail.password = mail_value

    RuntimeSettingsStore.save(runtime)

    secrets_path = runtime_path.with_suffix(".json.secrets")
    public_text = runtime_path.read_text(encoding="utf-8")
    secret_payload = json.loads(secrets_path.read_text(encoding="utf-8"))
    assert llm_value not in public_text
    assert research_value not in public_text
    assert mail_value not in public_text
    assert secret_payload["llm_connection_keys"] == {"connection-0": llm_value}
    assert secret_payload["research_api_key"] == research_value
    assert secret_payload["gmail_password"] == mail_value
    if os.name != "nt":  # Windows permissions are ACLs, not POSIX mode bits.
        assert stat.S_IMODE(runtime_path.stat().st_mode) == 0o600
        assert stat.S_IMODE(secrets_path.stat().st_mode) == 0o600
    assert not list(tmp_path.glob(".runtime_settings.json.*"))

    reloaded = RuntimeSettingsStore.load()
    assert reloaded.llm.connections[0].api_key == llm_value
    assert reloaded.research.api_key == research_value
    assert reloaded.gmail.password == mail_value


def test_the_old_main_model_becomes_a_connection_in_its_place(monkeypatch, tmp_path):
    """Settings saved with a separate main model load as one ordered list."""
    runtime_path = tmp_path / "runtime_settings.json"
    monkeypatch.setattr(settings, "RUNTIME_SETTINGS_PATH", str(runtime_path))
    secrets_path = runtime_path.with_suffix(".json.secrets")
    main_key = "test-main-key-placeholder"
    other_key = "test-other-key-placeholder"
    runtime_path.write_text(
        json.dumps(
            {
                "llm": {
                    "provider": "nvidia_nim",
                    "hosted_base_url": "https://integrate.api.nvidia.com/v1",
                    "hosted_model": "synthetic/main-model",
                    "vision_model": "synthetic/vision-model",
                    "chat_model": "synthetic/quick-model",
                    "bulk_model": "",
                    "main_position": 1,
                    "connections": [
                        {
                            "name": "connection-1",
                            "provider": "gemini",
                            "base_url": "https://example.invalid/v1",
                            "model": "synthetic/gemini",
                            "api_key": other_key,
                        },
                        {
                            "name": "connection-2",
                            "provider": "codex_cli",
                        },
                    ],
                }
            }
        ),
        encoding="utf-8",
    )
    secrets_path.write_text(json.dumps({"llm_api_key": main_key}), encoding="utf-8")

    loaded = RuntimeSettingsStore.load()

    order = [(c.name, c.provider, c.model, c.roles) for c in loaded.llm.connections]
    assert order == [
        ("connection-1", "gemini", "synthetic/gemini", ["chat", "bulk", "planning"]),
        ("connection-0", "nvidia_nim", "synthetic/quick-model", ["chat"]),
        (
            "connection-3",
            "nvidia_nim",
            "synthetic/main-model",
            ["chat", "bulk", "planning"],
        ),
        ("connection-2", "codex_cli", "", ["chat", "bulk", "planning"]),
    ]
    main = loaded.llm.connections[2]
    assert main.api_key == main_key and main.private_context
    assert main.vision_model == "synthetic/vision-model"
    assert loaded.llm.connections[0].api_key == other_key
    saved_settings = json.loads(runtime_path.read_text(encoding="utf-8"))["llm"]
    assert set(saved_settings) == {"connections", "allow_local_models"}
    public_text = runtime_path.read_text(encoding="utf-8")
    assert main_key not in public_text and other_key not in public_text
    saved_secrets = json.loads(secrets_path.read_text(encoding="utf-8"))
    assert saved_secrets["llm_api_key"] is None
    assert saved_secrets["llm_connection_keys"] == {
        "connection-1": other_key,
        "connection-0": main_key,
        "connection-3": main_key,
    }
    assert RuntimeSettingsStore.load().llm == loaded.llm
