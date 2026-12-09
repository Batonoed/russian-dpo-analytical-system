"""Настройки из config/config.yaml, переменные окружения DPO_* важнее."""
from __future__ import annotations

from functools import lru_cache
from typing import Literal

import yaml
from pydantic import BaseModel
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict

from dpo_monitor import paths


class ServerSettings(BaseModel):
    access_mode: Literal["local", "lan"] = "local"
    port: int = 8000
    open_browser: bool = True


class DatabaseSettings(BaseModel):
    port: int = 55432
    name: str = "dpo_monitor"


class SecuritySettings(BaseModel):
    session_hours: int = 12
    max_failed_logins: int = 5
    lockout_minutes: int = 15
    min_password_length: int = 8


class LoggingSettings(BaseModel):
    level: str = "INFO"


class ForecastSettings(BaseModel):
    horizon_days: int = 28
    backtest_origins: int = 6
    origin_step_days: int = 7
    # порог среднего числа ДПО-вакансий в день, с которого прогнозируется ряд субъекта
    min_daily_mean: float = 5.0
    min_history_days: int = 84
    interval_coverage: float = 0.8
    windows: dict[str, int] = {"seasonal_naive": 28, "sarimax": 84, "gbm": 140}
    # верхняя граница нормированной цели бустинга (доля среднего уровня ряда за 28 дней), пусто – без ограничения
    gbm_target_cap: float | None = 3.0
    # поправка на смещение выжившего, по умолчанию выключена (усиливает шум старых дней)
    use_adjusted_history: bool = False
    run_after_load: bool = True


class LabourForecastSettings(BaseModel):
    """Прогноз месячных показателей рынка труда."""
    horizon_months: int = 6
    backtest_origins: int = 24
    min_history_months: int = 48
    interval_coverage: float = 0.8
    territory_kinds: list[str] = ["country", "federal_district"]
    run_after_load: bool = True


class CollectorSettings(BaseModel):
    """Автоимпорт файлов внешнего сборщика вакансий."""
    enabled: bool = True
    # пусто – папка последнего ручного импорта
    directory: str | None = None
    check_interval_minutes: int = 60


class LoadRetrySettings(BaseModel):
    """Повтор плановой загрузки, завершившейся ошибкой (сайт источника на техработах, файл временно убран)."""
    enabled: bool = True
    after_hours: int = 6
    max_retries: int = 3


class StorageSettings(BaseModel):
    """Хранение. Устаревшие версии вакансий в stg удаляются, исходные файлы остаются в raw."""
    # Сколько дней хранить в stg версии вакансий, заменённые более новыми
    stg_superseded_days: int = 14
    # Предупреждение на операционном дашборде, если на диске рабочего каталога свободно меньше, ГБ
    min_free_gb: float = 5.0


class YamlSource(PydanticBaseSettingsSource):
    def get_field_value(self, field, field_name):  # pragma: no cover - не используется
        return None, field_name, False

    def __call__(self) -> dict:
        path = paths.config_file()
        if not path.exists():
            return {}
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="DPO_", env_nested_delimiter="__")

    server: ServerSettings = ServerSettings()
    database: DatabaseSettings = DatabaseSettings()
    security: SecuritySettings = SecuritySettings()
    logging: LoggingSettings = LoggingSettings()
    forecast: ForecastSettings = ForecastSettings()
    labour_forecast: LabourForecastSettings = LabourForecastSettings()
    collector: CollectorSettings = CollectorSettings()
    load_retry: LoadRetrySettings = LoadRetrySettings()
    storage: StorageSettings = StorageSettings()

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings):
        return init_settings, env_settings, YamlSource(settings_cls)


@lru_cache
def get_settings() -> Settings:
    return Settings()
