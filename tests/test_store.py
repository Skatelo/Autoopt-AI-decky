import json
import stat

import pytest

from autoopt.store import OPENROUTER_URL, GameStore, Settings

KEY = "sk-secret-1234567890"


def test_settings_file_is_private_and_public_view_hides_keys(tmp_path):
    settings = Settings(tmp_path)
    settings.update({"provider": "openai", "api_key": f" {KEY}\n", "search_provider": "tavily", "search_key": "tvly-abcdefghijkl"})
    assert stat.S_IMODE((tmp_path / "settings.json").stat().st_mode) == 0o600
    public = json.dumps(Settings(tmp_path).public())
    assert KEY not in public and "tvly-abcdefghijkl" not in public and "7890" in public
    assert Settings(tmp_path).api_keys == {"openai": KEY}


def test_loose_permissions_are_repaired(tmp_path):
    Settings(tmp_path).save()
    (tmp_path / "settings.json").chmod(0o644)
    Settings(tmp_path)
    assert stat.S_IMODE((tmp_path / "settings.json").stat().st_mode) == 0o600


def test_defaults_are_on_and_empty_key_keeps_the_saved_one(tmp_path):
    settings = Settings(tmp_path)
    assert settings.auto_optimize and settings.web_search and settings.provider == "gemini"
    settings.update({"provider": "gemini", "api_key": KEY})
    settings.update({"provider": "gemini", "api_key": "", "model": "x"})
    assert settings.api_keys["gemini"] == KEY


@pytest.mark.parametrize("payload", [
    {"provider": "evil"}, {"api_key": "a b"}, {"api_key": "a\nb"}, {"base_url": "http://example.com/v1"},
    {"base_url": "file:///etc/passwd"}, {"search_provider": "auto", "search_key": "x"},
])
def test_invalid_input_changes_nothing(tmp_path, payload):
    settings = Settings(tmp_path)
    with pytest.raises(ValueError):
        settings.update({"provider": "openai", "api_key": KEY, **payload})
    assert settings.provider == "gemini" and settings.api_keys == {}


@pytest.mark.parametrize("pasted", [f'"{KEY}"', f"\ufeff{KEY}\u200b\r\n", f" '{KEY}' "])
def test_characters_copied_along_with_a_key_are_dropped(tmp_path, pasted):
    settings = Settings(tmp_path)
    settings.update({"api_key": pasted})
    assert settings.api_keys["gemini"] == KEY


def test_key_is_not_sent_to_a_new_endpoint(tmp_path):
    settings = Settings(tmp_path)
    settings.update({"provider": "openrouter", "api_key": KEY})
    settings.update({"provider": "openrouter", "base_url": "https://other.example/v1"})
    assert "openrouter" not in settings.api_keys


def test_keys_env_import(tmp_path):
    env = tmp_path / "keys.env"
    env.write_text(f"# mine\nexport ANTHROPIC_API_KEY=\"{KEY}\"\nTAVILY_API_KEY=tvly-1\nOTHER=1\nAI_MODEL=m\n")
    settings = Settings(tmp_path)
    assert settings.import_keys_env() == ["ANTHROPIC_API_KEY", "TAVILY_API_KEY"]
    assert settings.provider == "claude" and settings.api_keys == {"claude": KEY}
    assert settings.search_keys == {"tavily": "tvly-1"} and settings.models == {"claude": "m"}
    assert stat.S_IMODE(env.stat().st_mode) == 0o600
    settings.update({"provider": "claude", "api_key": "newer-key"})
    again = Settings(tmp_path)
    assert again.import_keys_env() == [] and again.api_keys["claude"] == "newer-key"
    assert again.base_url == OPENROUTER_URL


def test_damaged_files_are_set_aside(tmp_path):
    (tmp_path / "optimized_games.json").write_text("{oops")
    assert GameStore(tmp_path).games == {}
    assert (tmp_path / "optimized_games.json.corrupt").read_text() == "{oops"


def test_tinyfish_key_from_keys_env(tmp_path):
    (tmp_path / "keys.env").write_text("TINYFISH_API_KEY=tf-1\nSEARCH_PROVIDER=tinyfish\n")
    settings = Settings(tmp_path)
    settings.import_keys_env()
    assert settings.search_keys == {"tinyfish": "tf-1"} and settings.search_provider == "tinyfish"
