from dataclasses import dataclass
from pathlib import Path

import tomllib

from roll.messages import Msg, set_language

CONFIG_DIR = Path.home() / ".config" / "roll"
CONFIG_FILE = CONFIG_DIR / "config.toml"

VALID_LANGS = {"RU", "EN"}


@dataclass(frozen=True)
class Config:
    archives: list[Path]
    lang: str = "EN"


def save_config(config: Config) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with CONFIG_FILE.open("w", encoding="utf-8") as file:
        file.write(f'lang = "{config.lang}"\n')
        file.write("archives = [\n")
        for archive in config.archives:
            file.write(f'  "{archive}",\n')
        file.write("]\n")
    set_language(config.lang)


def read_config_data() -> dict:
    if CONFIG_FILE.exists():
        with CONFIG_FILE.open("rb") as file:
            data = tomllib.load(file)
    else:
        raise FileNotFoundError("roll is not initialized.")

    if not isinstance(data, dict):
        raise ValueError(f"Invalid config format in {CONFIG_FILE}")

    return data


def load_config() -> Config:
    try:
        data = read_config_data()
        archives = archive_paths(data)
    except ValueError as exc:  # broken TOML too
        raise ValueError(f"{Msg.CONFIG_INVALID} {CONFIG_FILE} ({exc})") from None
    if not archives:
        raise FileNotFoundError("roll is not initialized.")

    return Config(archives=archives, lang=_lang(data))


def archive_paths(data: dict) -> list[Path]:
    archives = data.get("archives", [])
    if archives == [] and data.get("archive"):
        archives = [data["archive"]]
    # A single text would be read as a list of its letters.
    if not isinstance(archives, list) or not all(isinstance(a, str) for a in archives):
        raise ValueError(Msg.CONFIG_ARCHIVES)
    return [Path(archive) for archive in archives]


def _lang(data: dict) -> str:
    lang = str(data.get("lang", "EN")).upper()
    return lang if lang in VALID_LANGS else "EN"


def load_lang() -> str:
    """English without a readable config; the commands report what is wrong with it."""
    try:
        return _lang(read_config_data())
    except OSError, ValueError:
        return "EN"


def set_lang(lang: str) -> Config:
    current = load_config()
    updated = Config(archives=current.archives, lang=lang.upper())
    save_config(updated)
    return updated


# On import: some help texts are resolved while the modules of the CLI load, and --help
# never reaches a command.
set_language(load_lang())
