"""Вкладки интерфейса для каждой роли."""
from __future__ import annotations

TABS: dict[str, list[dict[str, str]]] = {
    "admin": [
        {"id": "users", "title": "Пользователи"},
        {"id": "account", "title": "Моя учётная запись"},
        {"id": "audit", "title": "Журнал аудита"},
        {"id": "backups", "title": "Резервные копии"},
        {"id": "settings", "title": "Настройки"},
    ],
    "engineer": [
        {"id": "sources", "title": "Источники"},
        {"id": "pipeline", "title": "ETL-конвейер"},
        {"id": "data", "title": "Данные"},
        {"id": "logs", "title": "Логи"},
        {"id": "ops-dashboard", "title": "Операционный дашборд"},
    ],
    "methodist": [
        {"id": "quality", "title": "Проверки качества"},
        {"id": "quarantine", "title": "Карантин"},
        {"id": "form-versions", "title": "Версии бланка"},
        {"id": "marker-review", "title": "Проверка словаря"},
    ],
    "analyst": [
        {"id": "subject-dashboard", "title": "Предметный дашборд"},
        {"id": "region-map", "title": "Карта субъектов"},
        {"id": "compare", "title": "Сравнение"},
        {"id": "pk", "title": "Своды 1-ПК"},
        {"id": "forecast", "title": "Прогноз"},
        {"id": "marts", "title": "Витрины"},
        {"id": "lineage", "title": "Происхождение показателей"},
    ],
}


def tabs_for(role: str) -> list[dict[str, str]]:
    return TABS.get(role, [])
