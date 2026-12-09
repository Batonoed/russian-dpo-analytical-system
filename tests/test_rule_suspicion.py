"""Пояснение к подозрению на ошибку контрольного соотношения."""
import sys
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from dpo_monitor.api.quality import suspicion_text  # noqa: E402


def test_caption_gap_single_and_many():
    assert suspicion_text("caption_gap", [26], 7, None).startswith("В редакции бланка №7 то же соотношение включает слагаемое 26, оно есть")
    assert "слагаемые 25, 26, они есть" in suspicion_text("caption_gap", [25, 26], 7, None)


def test_high_failure_and_none():
    assert suspicion_text("high_failure", None, None, Decimal("0.9231")) == "Нарушено в 92 % проверок. Вероятно, ошибка правила, а не данных"
    assert suspicion_text(None, None, None, None) is None
