"""Сопоставление названий территорий со справочником core.territories."""
from __future__ import annotations

import re

GENERIC_WORDS = {"республика", "область", "край", "автономный", "автономная", "округ", "г", "город",
                 "федеральная", "территория", "народная"}


def normalize_name(name: str) -> str:
    """Ключ – значимые слова без родовых терминов в алфавитном порядке."""
    text = name.lower().replace("ё", "е")
    text = re.sub(r"[—–\-()«»\"]", " ", text)
    words = sorted(w for w in re.findall(r"[а-я]+", text) if w not in GENERIC_WORDS)
    return " ".join(words)


class TerritoryIndex:
    def __init__(self, conn) -> None:
        self.by_key: dict[str, str] = {}
        self.by_kladr: dict[str, str] = {}
        self.names: dict[str, str] = {}
        rows = conn.execute("select code, name, kladr_code from core.territories").fetchall()
        for row in rows:
            self.by_key[normalize_name(row["name"])] = row["code"]
            self.names[row["code"]] = row["name"]
            if row["kladr_code"]:
                self.by_kladr[row["kladr_code"]] = row["code"]
        # Краткая форма до тире, как у Росстата («Чувашская Республика – Чувашия»)
        for row in rows:
            short = re.split(r"\s+[—–-]\s+", row["name"])[0]
            if short != row["name"]:
                self.by_key.setdefault(normalize_name(short), row["code"])
        for row in conn.execute("select alias, territory_code from core.territory_aliases").fetchall():
            self.by_key[normalize_name(row["alias"])] = row["territory_code"]

    def resolve_name(self, name: str | None) -> str | None:
        return self.by_key.get(normalize_name(name)) if name else None

    def resolve_kladr(self, code: str | None) -> str | None:
        return self.by_kladr.get(code) if code else None
