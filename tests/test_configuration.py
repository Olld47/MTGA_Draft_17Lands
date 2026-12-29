import json
import os
import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

# Import the functions to be tested
from src.configuration import (
    CONFIG_FILE,
    read_configuration,
    write_configuration,
    reset_configuration,
    Configuration,
    get_config_path,
    Settings,
)


def test_pytest_isolates_preferences_before_collection():
    directory = os.environ.get("MTGA_DRAFT_TOOL_CONFIG_DIR")
    assert directory, "pytest must redirect preferences before importing the app"
    assert Path(CONFIG_FILE) == Path(directory) / "config.json"
    # Import itself is side-effect free; profile isolation is what matters here.


@pytest.mark.parametrize("local_config", [False, True])
def test_isolated_preferences_in_fresh_process(tmp_path, local_config):
    """Import, save and reset must leave user and checkout preferences alone."""
    home = tmp_path / "home"
    home.mkdir()
    local = tmp_path / "config.json"
    original = '{"settings":{"language":"zh"}}'
    if local_config:
        local.write_text(original, encoding="utf-8")

    profile = tmp_path / "profile"
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), APPDATA=str(home))
    env["MTGA_DRAFT_TOOL_CONFIG_DIR"] = str(profile)
    env["PYTHONPATH"] = os.pathsep.join(
        [str(Path(__file__).resolve().parents[1]), env.get("PYTHONPATH", "")]
    )
    code = """
from src import configuration as cfg

# This branch has no import-time writes: boot calls init_configuration first.
assert cfg.init_configuration()
config, loaded = cfg.read_configuration()
assert loaded and config == cfg.Configuration()
config.settings.language = "zh"
assert cfg.write_configuration(config)
assert cfg.read_configuration() == (config, True)
assert cfg.reset_configuration()
assert cfg.read_configuration() == (cfg.Configuration(), True)
"""
    subprocess.run(
        [sys.executable, "-c", code], cwd=tmp_path, env=env, check=True, timeout=60
    )
    assert (profile / "config.json").is_file()
    assert not list(home.rglob("config.json"))
    if local_config:
        assert local.read_text(encoding="utf-8") == original
    else:
        assert not local.exists()


@pytest.fixture
def example_configuration():
    # Create an example Configuration object for testing
    config = Configuration()
    config.features.override_scale_factor = 1.5
    config.features.images_enabled = False
    return config


def test_read_configuration_existing_file(tmp_path, example_configuration):
    # Create a temporary file for testing
    file_location = tmp_path / "config.json"

    # Write the example configuration to the temporary file
    with open(file_location, "w") as f:
        json.dump(example_configuration.model_dump(), f)

    # Test reading the configuration from an existing file
    config, success = read_configuration(file_location)

    # Assert that the configuration was successfully read
    assert success is True

    # Assert that the returned configuration matches the example configuration
    assert config == example_configuration


def test_read_configuration_ignores_removed_hotkey_setting(
    tmp_path, example_configuration
):
    # Configs saved by older versions still carry the removed hotkey flag.
    data = example_configuration.model_dump()
    data["features"]["hotkey_enabled"] = True
    file_location = tmp_path / "config.json"
    with open(file_location, "w") as f:
        json.dump(data, f)

    config, success = read_configuration(file_location)

    assert success is True
    assert config == example_configuration
    assert "hotkey_enabled" not in config.features.model_dump()


def test_read_configuration_nonexistent_file(tmp_path):
    # Create a temporary file location for testing (nonexistent file)
    file_location = tmp_path / "nonexistent.json"

    # Test reading the configuration from a nonexistent file
    config, success = read_configuration(file_location)

    # Assert that the configuration was not successfully read
    assert success is False

    # Assert that the returned configuration is a new Configuration object
    assert isinstance(config, Configuration)
    assert config == Configuration()


def test_write_configuration(tmp_path, example_configuration):
    # Create a temporary file for testing
    file_location = tmp_path / "config.json"

    # Test writing the configuration
    success = write_configuration(example_configuration, file_location)

    # Assert that the configuration was successfully written
    assert success is True

    # Read the written configuration file
    with open(file_location, "r") as f:
        written_config = json.load(f)

    # Assert that the written configuration matches the example configuration
    assert written_config == example_configuration.model_dump()


def test_reset_configuration(tmp_path, example_configuration):
    # Create a temporary file for testing
    file_location = tmp_path / "config.json"

    # Write the example configuration to the temporary file
    with open(file_location, "w") as f:
        json.dump(example_configuration.model_dump(), f)

    # Test resetting the configuration
    success = reset_configuration(file_location)

    # Assert that the configuration was successfully reset
    assert success is True

    # Read the reset configuration file
    with open(file_location, "r") as f:
        reset_config = json.load(f)

    # Create a new empty Configuration object
    empty_config = Configuration()

    # Assert that the reset configuration matches the empty Configuration object
    assert reset_config == empty_config.model_dump()


def test_get_config_path():
    """Verify get_config_path returns correct OS-specific paths."""

    # Mock expanduser to simulate home directory expansion safely
    def mock_expanduser(path):
        return path.replace("~", "/User/Home")

    # Windows Case
    # We use a simple path string for APPDATA to avoid confusion with drive letters vs root on different OS runners
    mock_appdata = "AppData"
    with (
        patch("sys.platform", "win32"),
        patch.dict(os.environ, {"APPDATA": mock_appdata}),
        patch("os.path.exists", return_value=True),
    ):
        # Expected: AppData/MTGA_Draft_Tool/config.json (separators match runner OS)
        expected = os.path.join(mock_appdata, "MTGA_Draft_Tool", "config.json")
        assert get_config_path() == expected

    # Mac Case
    with (
        patch("sys.platform", "darwin"),
        patch("os.path.expanduser", side_effect=mock_expanduser),
        patch("os.path.exists", return_value=True),
    ):
        # On Mac logic: expanduser("~/Library/Application Support") -> "/User/Home/Library/Application Support"
        # We assume the runner's os.path.join handles the separators for the runner's OS
        expected = os.path.join(
            "/User/Home/Library/Application Support", "MTGA_Draft_Tool", "config.json"
        )
        assert get_config_path() == expected

    # Linux Case
    with (
        patch("sys.platform", "linux"),
        patch("os.path.expanduser", side_effect=mock_expanduser),
        patch("os.path.exists", return_value=True),
    ):
        # On Linux logic: expanduser("~/.config") -> "/User/Home/.config"
        expected = os.path.join("/User/Home/.config", "MTGA_Draft_Tool", "config.json")
        assert get_config_path() == expected


def test_language_validator_accepts_listed_and_falls_back():
    """Settings.language accepts the constants.LANGUAGE_LIST values and falls
    back to the default on anything else (mirrors validate_desktop_theme)."""
    from src import constants

    assert Settings().language == constants.LANGUAGE_DEFAULT
    assert Settings(language="zh").language == "zh"
    assert Settings(language="fr").language == constants.LANGUAGE_DEFAULT


def test_read_configuration_ignores_removed_tk_fields(tmp_path):
    """Old configs carrying the removed tkinter settings still load: unknown
    keys are ignored by Pydantic, so no migration or compatibility alias is
    needed for the legacy fields."""
    file_location = tmp_path / "config.json"
    legacy = {
        "settings": {
            "default_ui": "tkinter",
            "theme": "Dark",
            "theme_base": "clam",
            "theme_palette": "Neutral",
            "theme_custom_path": "",
            "show_splash_screen": True,
            "table_width": 270,
            "main_window_geometry": "600x1080",
            "paned_window_sash": 500,
            "dashboard_sash": 800,
            "collapsible_states": {"sidebar_panel": True},
            "ui_size": "100%",
        }
    }
    with open(file_location, "w") as f:
        json.dump(legacy, f)

    config, success = read_configuration(file_location)

    assert success is True
    assert config.settings.ui_size == "100%"


def test_write_configuration_drops_removed_tk_fields(tmp_path):
    """Reserializing an old config strips the removed keys: the next save
    permanently cleans them out without a migration pass, while kept desktop
    fields survive untouched."""
    file_location = tmp_path / "config.json"
    legacy = {
        "settings": {
            "default_ui": "tkinter",
            "theme": "Dark",
            "table_width": 270,
            "ui_size": "120%",
            "desktop_theme": "Dark",
            "language": "zh",
        }
    }
    with open(file_location, "w") as f:
        json.dump(legacy, f)
    config, _ = read_configuration(file_location)

    success = write_configuration(config, file_location)

    assert success is True
    with open(file_location, "r") as f:
        written = json.load(f)
    removed = {
        "default_ui",
        "theme",
        "theme_base",
        "theme_palette",
        "theme_custom_path",
        "show_splash_screen",
        "table_width",
        "main_window_geometry",
        "paned_window_sash",
        "dashboard_sash",
        "collapsible_states",
    }
    assert not removed & set(written["settings"])
    assert written["settings"]["ui_size"] == "120%"
    assert written["settings"]["desktop_theme"] == "Dark"
    assert written["settings"]["language"] == "zh"


def test_write_configuration_error_notifier(tmp_path, example_configuration):
    """A registered error notifier is invoked when the config write fails."""
    from src import configuration as config_module

    calls = []
    config_module.set_error_notifier(lambda title, msg: calls.append((title, msg)))
    try:
        # Force a write failure via an unwritable path replacement
        with patch("os.replace", side_effect=OSError("locked")):
            success = write_configuration(
                example_configuration, str(tmp_path / "config.json")
            )
        assert success is False
        assert len(calls) == 1
        assert calls[0][0] == "Settings Save Error"
        assert "locked" in calls[0][1]
    finally:
        config_module.set_error_notifier(None)


def test_write_configuration_no_notifier(tmp_path, example_configuration):
    """Without a notifier, a failed write is logged but raises nothing."""
    from src import configuration as config_module

    config_module.set_error_notifier(None)
    with patch("os.replace", side_effect=OSError("locked")):
        success = write_configuration(
            example_configuration, str(tmp_path / "config.json")
        )
    assert success is False


# --- init_configuration (explicit boot-time init) ----------------------------


def test_init_configuration_creates_defaults_when_missing(tmp_path):
    """init_configuration materializes a default config at the target path
    (creating parent dirs) when none exists yet."""
    from src.configuration import init_configuration

    file_location = tmp_path / "nested" / "config.json"

    success = init_configuration(str(file_location))

    assert success is True
    assert file_location.exists()
    config, read_ok = read_configuration(str(file_location))
    assert read_ok is True
    assert config == Configuration()


def test_init_configuration_leaves_existing_file_untouched(tmp_path):
    """init_configuration is a no-op when the file already exists — it must
    never overwrite a user's saved settings."""
    from src.configuration import init_configuration

    file_location = tmp_path / "config.json"
    file_location.write_text('{"settings": {"language": "zh"}}')

    success = init_configuration(str(file_location))

    assert success is True
    assert json.loads(file_location.read_text())["settings"]["language"] == "zh"


def test_init_configuration_default_writes_user_config_in_subprocess(tmp_path):
    """First-boot semantics: init_configuration() with no argument creates
    the default config at the platform user path (HOME/APPDATA redirected to
    tmp) when no local config exists — the behavior the launcher and desktop
    bridge rely on. Subprocess because the module's default argument is bound
    at import time in this process."""
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    base = tmp_path / "base"
    home = tmp_path / "home"
    appdata = tmp_path / "appdata"
    for root in (base, home, appdata):
        root.mkdir()

    env = dict(os.environ)
    env.pop("MTGA_DRAFT_TOOL_CONFIG_DIR", None)  # do not inherit pytest's profile
    env["PYTHONPATH"] = repo_root
    env["HOME"] = str(home)
    env["APPDATA"] = str(appdata)

    result = subprocess.run(
        [sys.executable, "-c", "from src.configuration import init_configuration; import sys; sys.exit(0 if init_configuration() else 1)"],
        cwd=str(base),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr

    created = [
        p for root in (home, appdata) for p in root.rglob("config.json")
    ]
    assert len(created) == 1, f"expected one config.json under user roots, got {created}"
    config, read_ok = read_configuration(str(created[0]))
    assert read_ok is True
    assert config == Configuration()


# --- import-time purity guard (hermeticity) ----------------------------------


def test_importing_configuration_writes_nothing_to_disk(tmp_path):
    """Guard: importing src.configuration must create no files or directories
    anywhere — neither the user config dir (the no-local-config.json fallback
    used to makedirs + write it) nor the Debug log folder. Runs in a
    subprocess with cwd/HOME/APPDATA redirected to fresh temp roots because
    the module is already imported in this process."""
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    base = tmp_path / "base"
    home = tmp_path / "home"
    appdata = tmp_path / "appdata"
    for root in (base, home, appdata):
        root.mkdir()

    env = dict(os.environ)
    env["PYTHONPATH"] = repo_root
    env["HOME"] = str(home)
    env["APPDATA"] = str(appdata)

    result = subprocess.run(
        [sys.executable, "-c", "import src.configuration"],
        cwd=str(base),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr

    for root in (base, home, appdata):
        leftovers = [
            str(p)
            for p in root.rglob("*")
            if p.name in {"config.json", "Debug", "debug.log", "MTGA_Draft_Tool"}
        ]
        assert leftovers == [], f"import created files under {root}: {leftovers}"
