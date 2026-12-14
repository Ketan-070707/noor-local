"""Emplacements des fichiers de NOOR.

Programme : le dossier du projet (remplacable lors d'une mise a jour).
Donnees   : %APPDATA%\\NOOR (conserve aux mises a jour et reinstallations).
La variable d'environnement NOOR_DATA_DIR permet de rediriger les donnees (tests).
"""
from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "NOOR"


def app_root() -> Path:
    return Path(__file__).resolve().parents[2]


def assets_dir() -> Path:
    return app_root() / "assets"


def asset(name: str) -> Path:
    return assets_dir() / name


def data_dir() -> Path:
    override = os.environ.get("NOOR_DATA_DIR")
    if override:
        return Path(override)
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    return Path(base) / APP_NAME


def logs_dir() -> Path:
    return data_dir() / "logs"


def images_dir() -> Path:
    return data_dir() / "images"


def exports_dir() -> Path:
    return data_dir() / "exports"


def config_file() -> Path:
    return data_dir() / "settings.json"


def db_file() -> Path:
    return data_dir() / "noor.db"


def ensure_dirs() -> None:
    for d in (data_dir(), logs_dir(), images_dir(), exports_dir()):
        d.mkdir(parents=True, exist_ok=True)
