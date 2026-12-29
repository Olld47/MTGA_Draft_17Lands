"""This module encompasses functions for reading from, writing to, and resetting the configuration file"""

import json
import os
import sys
import tempfile
import threading
from pydantic import BaseModel, field_validator, Field
from typing import Callable, List, Dict, Optional, Tuple
from src import constants
from src.logger import create_logger
from src.constants import BASE_DIR

logger = create_logger()
CONFIG_LOCK = threading.RLock()

# Pluggable UI-agnostic error notifier; unset, errors are only logged.
_error_notifier: Optional[Callable[[str, str], None]] = None


def set_error_notifier(notifier: Optional[Callable[[str, str], None]]):
    """Registers a callable(title, message) used to surface config errors to the user."""
    global _error_notifier
    _error_notifier = notifier


def get_config_path():
    """Returns the platform-specific path for the configuration file.

    Pure path computation: nothing is created here. Writers
    (write_configuration / init_configuration) ensure their own parent
    directories, so importing this module never touches the real user dir.
    """
    app_name = "MTGA_Draft_Tool"
    if sys.platform == "win32":
        base_path = os.getenv("APPDATA")
    elif sys.platform == "darwin":
        base_path = os.path.expanduser("~/Library/Application Support")
    else:  # Linux/Unix
        base_path = os.path.expanduser("~/.config")

    return os.path.join(base_path, app_name, "config.json")


# Portable mode (config.json beside the app) takes precedence over the user
# folder, as documented in AGENTS.md. An explicit MTGA_DRAFT_TOOL_CONFIG_DIR
# is an intentional override for isolated profiles and test runs, so it comes
# before automatic discovery. Selection is pure at import time: no directory
# is created and no file is written until init_configuration /
# write_configuration run.
_config_dir = os.environ.get("MTGA_DRAFT_TOOL_CONFIG_DIR")
LOCAL_CONFIG = os.path.join(BASE_DIR, "config.json")
if _config_dir:
    CONFIG_FILE = os.path.abspath(os.path.join(_config_dir, "config.json"))
elif os.path.exists(LOCAL_CONFIG):
    CONFIG_FILE = LOCAL_CONFIG
else:
    CONFIG_FILE = get_config_path()


class DeckType(BaseModel):
    """This class holds the data for the various deck types (Aggro, Mid, and Control)"""

    distribution: list = Field(default_factory=lambda: [0, 0, 0, 0, 0, 0, 0])
    maximum_card_count: int = 0
    recommended_creature_count: int = 0
    cmc_average: float = 0.0


class Settings(BaseModel):
    """This class holds UI settings"""

    overlay_geometry: str = "300x600+50+50"

    column_configs: Dict[str, List[str]] = Field(
        default_factory=lambda: {
            "pack_table": ["name", "value", "gihwr"],
            "missing_table": ["name", "alsa"],
            "taken_table": ["name", "count", "gihwr"],
            "compare_table": ["name", "gihwr", "iwd"],
            "overlay_table": ["name", "value", "gihwr"],
            "overlay_pool_table": ["name", "count", "gihwr"],
        }
    )

    table_sort_states: Dict[str, dict] = Field(default_factory=dict)
    column_display_orders: Dict[str, List[str]] = Field(default_factory=dict)
    deck_filter: str = constants.DECK_FILTER_DEFAULT
    filter_format: str = constants.DECK_FILTER_FORMAT_COLORS
    result_format: str = constants.RESULT_FORMAT_WIN_RATE
    ui_size: str = constants.UI_SIZE_DEFAULT
    # The pytauri desktop UI's appearance; the React frontend maps this to its
    # light/dark/system themes.
    desktop_theme: str = constants.DESKTOP_THEME_DEFAULT
    # UI language for the pytauri desktop (frontend picks the locale dict from
    # this).
    language: str = constants.LANGUAGE_DEFAULT

    # Core Feature Toggles
    always_on_top: bool = False
    card_colors_enabled: bool = False
    draft_log_enabled: bool = True
    update_notifications_enabled: bool = True
    missing_notifications_enabled: bool = True
    auto_sync_datasets: bool = True

    # System Paths (Restored)
    arena_log_location: str = ""
    # True when the user set arena_log_location manually in Settings; a pinned
    # location outranks auto-discovery and is never overwritten by it.
    arena_log_pinned: bool = False
    database_location: str = ""

    # Tracks the app version of the last successful launch so we can run one-time
    # migrations on upgrade (e.g. forcing a corrected-dataset refresh).
    last_run_version: str = ""

    @field_validator("deck_filter")
    @classmethod
    def validate_deck_filter(cls, value, info):
        allowed_values = constants.DECK_FILTERS
        if value not in allowed_values:
            return cls.model_fields[info.field_name].default
        return value

    @field_validator("filter_format")
    @classmethod
    def validate_filter_format(cls, value, info):
        allowed_values = constants.DECK_FILTER_FORMAT_LIST
        if value not in allowed_values:
            return cls.model_fields[info.field_name].default
        return value

    @field_validator("result_format")
    @classmethod
    def validate_result_format(cls, value, info):
        allowed_values = constants.RESULT_FORMAT_LIST
        if value not in allowed_values:
            return cls.model_fields[info.field_name].default
        return value

    @field_validator("ui_size")
    @classmethod
    def validate_ui_size(cls, value, info):
        allowed_values = constants.UI_SIZE_DICT
        if value not in allowed_values:
            return cls.model_fields[info.field_name].default
        return value

    @field_validator("desktop_theme")
    @classmethod
    def validate_desktop_theme(cls, value, info):
        allowed_values = constants.DESKTOP_THEME_LIST
        if value not in allowed_values:
            return cls.model_fields[info.field_name].default
        return value

    @field_validator("language")
    @classmethod
    def validate_language(cls, value, info):
        allowed_values = constants.LANGUAGE_LIST
        if value not in allowed_values:
            return cls.model_fields[info.field_name].default
        return value


class CardLogic(BaseModel):
    """This class represents the configuration for card logic within the application"""

    minimum_creatures: int = 9
    minimum_noncreatures: int = 6
    ratings_threshold: int = 500
    alsa_weight: float = 0.0
    iwd_weight: float = 0.0
    deck_mid: DeckType = DeckType(
        distribution=[0, 0, 4, 3, 2, 1, 0],
        maximum_card_count=23,
        recommended_creature_count=15,
        cmc_average=3.04,
    )
    deck_aggro: DeckType = DeckType(
        distribution=[0, 2, 5, 3, 0, 0, 0],
        maximum_card_count=24,
        recommended_creature_count=17,
        cmc_average=2.40,
    )
    deck_control: DeckType = DeckType(
        distribution=[0, 0, 3, 2, 2, 1, 0],
        maximum_card_count=22,
        recommended_creature_count=10,
        cmc_average=3.68,
    )


class Features(BaseModel):
    """This class represents a collection of features that can be enabled or disabled within the overlay"""

    override_scale_factor: float = 0.0
    images_enabled: bool = True


class CardData(BaseModel):
    """This class holds the data used for building a card list from the local Arena files"""

    database_size: int = 0
    latest_dataset: str = ""
    # Filenames deleted by the user; kept separately from the dataset cache so a
    # deleted dataset is not silently restored by the next automatic sync.
    excluded_datasets: List[str] = Field(default_factory=list)
    last_check: float = 0
    last_auto_check: float = 0
    # UTC date (YYYY-MM-DD) the cloud datasets were last auto-refreshed. Drives
    # the once-per-natural-day auto-sync gate; manual downloads ignore it.
    last_auto_sync_date: str = ""


class Configuration(BaseModel):
    """This class groups together the data stored in the config.json file"""

    settings: Settings = Field(default_factory=lambda: Settings())
    card_logic: CardLogic = Field(default_factory=lambda: CardLogic())
    features: Features = Field(default_factory=lambda: Features())
    card_data: CardData = Field(default_factory=lambda: CardData())


def read_configuration(file_location: str = CONFIG_FILE) -> Tuple[Configuration, bool]:
    """Reads the configuration object from disk safely."""
    config_object = Configuration()
    success = False

    try:
        with open(file_location, "r", encoding="utf8", errors="replace") as data:
            file_content = data.read()
            if not file_content.strip():
                raise json.JSONDecodeError("File is empty", file_content, 0)

            config_data = json.loads(file_content)

        config_object = Configuration.model_validate(config_data)
        success = True
    except (FileNotFoundError, json.JSONDecodeError) as error:
        logger.warning(f"Using default config. Could not read {file_location}: {error}")
    except Exception as error:
        logger.error(f"Unexpected error loading config: {error}")

    return config_object, success


def write_configuration(
    config_object: Configuration, file_location: str = CONFIG_FILE
) -> bool:
    """Atomically writes the configuration object to disk using Pydantic's native JSON dumper."""
    success = False

    with CONFIG_LOCK:
        try:
            dir_name = os.path.dirname(file_location)

            # Ensure the target directory actually exists before writing
            if not os.path.exists(dir_name):
                os.makedirs(dir_name)

            fd, tmp_path = tempfile.mkstemp(dir=dir_name, suffix=".tmp")

            with os.fdopen(fd, "w", encoding="utf8") as data:
                # Use Pydantic's native JSON dumper to guarantee 100% safe serialization
                json_str = config_object.model_dump_json(indent=4)
                data.write(json_str)

            # Atomic replacement prevents 0-byte corruption
            os.replace(tmp_path, file_location)
            success = True

        except Exception as error:
            logger.error(f"Config write error: {error}")
            print(f"Failed to save settings to {file_location}: {error}")

            # ALERT THE USER IF SAVING FAILS (Anti-virus, OneDrive sync locks, etc.)
            if _error_notifier:
                try:
                    _error_notifier(
                        "Settings Save Error",
                        f"Could not save preferences to {file_location}.\n\nThis is usually caused by an Anti-Virus or OneDrive temporarily locking the file.\n\nError: {error}",
                    )
                except Exception:
                    pass

            # Clean up the temp file if the replace failed
            try:
                if "tmp_path" in locals() and os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except Exception:
                pass

    return success


def reset_configuration(file_location: str = CONFIG_FILE) -> bool:
    """function is responsible for reseting the contents of a Configuration object to a specified file location"""
    config_object = Configuration()
    success = False
    try:
        # Ensure the target directory exists before writing
        dir_name = os.path.dirname(file_location)
        if dir_name and not os.path.exists(dir_name):
            os.makedirs(dir_name)
        with open(file_location, "w", encoding="utf8", errors="replace") as data:
            json.dump(config_object.model_dump(), data, ensure_ascii=False, indent=4)
        success = True
    except (FileNotFoundError, TypeError, OSError) as error:
        logger.error(error)

    return success


def init_configuration(file_location: str = CONFIG_FILE) -> bool:
    """Ensure a config file exists at file_location, writing defaults when
    missing (parent directories auto-created).

    Explicit boot-time replacement for the removed import-time safety check.
    The launcher (main.py) and the desktop bridge call it before reading the
    config, so a first launch still materializes the file — but merely
    importing this module performs no filesystem writes.
    """
    if os.path.exists(file_location):
        return True
    return write_configuration(Configuration(), file_location)
