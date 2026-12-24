"""Реестр загрузчиков источников."""
from dpo_monitor.etl.base import Source
from dpo_monitor.etl.sources.cbr_key_rate import CbrKeyRateSource
from dpo_monitor.etl.sources.minobr_1pk import Minobr1PkSource
from dpo_monitor.etl.sources.prod_calendar import ProdCalendarSource
from dpo_monitor.etl.sources.rosstat_labour import RosstatLabourSource
from dpo_monitor.etl.sources.rosstat_vacant import RosstatVacantSource
from dpo_monitor.etl.sources.trudvsem import TrudvsemSource


def all_sources() -> list[Source]:
    return [CbrKeyRateSource(), Minobr1PkSource(), ProdCalendarSource(), RosstatLabourSource(), RosstatVacantSource(),
            TrudvsemSource()]
