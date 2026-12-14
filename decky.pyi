"""
Type hints for Decky Loader's injected `decky` runtime module.
This file is for development/type-checking only; the loader provides `decky` at runtime.
"""

from __future__ import annotations

from logging import Logger
from typing import Any

# Version / identity
DECKY_VERSION: str
DECKY_USER: str
DECKY_USER_HOME: str
DECKY_HOME: str

DECKY_PLUGIN_SETTINGS_DIR: str
DECKY_PLUGIN_RUNTIME_DIR: str
DECKY_PLUGIN_LOG_DIR: str
DECKY_PLUGIN_DIR: str
DECKY_PLUGIN_LOG: str

DECKY_PLUGIN_NAME: str
DECKY_PLUGIN_VERSION: str
DECKY_PLUGIN_AUTHOR: str

logger: Logger

async def emit(event: str, *args: Any) -> None: ...

def migrate_settings(old_path: str, new_dir: str) -> None: ...
def migrate_runtime(old_path: str, new_dir: str) -> None: ...
def migrate_logs(old_path: str, new_dir: str) -> None: ...
