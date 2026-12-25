"""Пояснение к подозрению на ошибку контрольного соотношения, название версии бланка."""
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dpo_monitor.api.quality import suspicion_text  # noqa: E402
from dpo_monitor.etl.sources.minobr_1pk import form_years  # noqa: E402


def test_caption_gap_single_and_many():
    assert suspicion_text("caption_gap", [26], "2018", None) == ("В бланке 2018 года то же соотношение включает слагаемое 26, "
                                                                 "оно есть и в этом бланке. Вероятно, подпись неполная")
    assert suspicion_text("caption_gap", [25, 26], "2021–2025", None).startswith("В бланке 2021–2025 годов то же соотношение включает "
                                                                                  "слагаемые 25, 26, они есть и в этом бланке")


def test_form_is_named_by_years():
    assert form_years({"valid_from_year": 2018, "valid_to_year": 2018}) == "2018 г."
    assert form_years({"valid_from_year": 2021, "valid_to_year": 2025}) == "2021–2025 гг."


def test_high_failure_and_none():
    assert suspicion_text("high_failure", None, None, Decimal("0.9231")) == "Нарушено в 92 % проверок. Вероятно, ошибка правила, а не данных"
    assert suspicion_text(None, None, None, None) is None
