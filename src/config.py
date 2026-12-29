"""Worker settings and startup directory initialization."""

from utils.config_io import resolve_project_relative_path as resolve_project_relative_path
from utils.runtime_settings import (
    PROJECT_ROOT as PROJECT_ROOT,
    ConfigurationLoadError as ConfigurationLoadError,
    LLMConfig as LLMConfig,
    Settings as Settings,
    load_runtime_settings as load_runtime_settings,
)


settings = load_runtime_settings()
settings.ensure_directories()
