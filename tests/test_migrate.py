"""Контрольные суммы SQL-скриптов. Комментарии на них не влияют, код применённых скриптов не меняется."""
import hashlib

import pytest

from dpo_monitor import paths
from dpo_monitor.db.migrate import APP_SCRIPTS, LEGACY_CHECKSUMS, REPLACEABLE_SCRIPTS, code_checksum, strip_comments


def test_strip_comments_keeps_strings():
    text = "select 'a -- b', \"x--y\" -- комментарий\n\n-- строка комментария\nfrom t;  \n"
    assert strip_comments(text) == "select 'a -- b', \"x--y\"\nfrom t;"
    assert strip_comments("select 'it''s -- not' -- да\n") == "select 'it''s -- not'"


def test_comments_do_not_change_checksum():
    assert code_checksum("-- заголовок\ncreate table t (a int); -- поле\n") == code_checksum("create table t (a int);\n")
    assert code_checksum("create table t (a int);") != code_checksum("create table t (b int);")


@pytest.mark.parametrize("name", [n for n in APP_SCRIPTS if n not in REPLACEABLE_SCRIPTS])
def test_applied_scripts_code_unchanged(name):
    # Применённый скрипт можно переписывать только в комментариях, иначе существующие базы не запустятся
    if name in LEGACY_CHECKSUMS:
        assert code_checksum((paths.sql_dir() / name).read_text(encoding="utf-8")) == LEGACY_CHECKSUMS[name][1]


def test_legacy_checksums_are_sha256():
    for full, code in LEGACY_CHECKSUMS.values():
        assert len(full) == len(code) == len(hashlib.sha256().hexdigest())
