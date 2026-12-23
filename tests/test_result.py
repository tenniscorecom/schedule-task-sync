"""タスク作成・本アポ切替で共通の、結果の CSV と Excel の読み方。"""

import datetime as dt

import pytest
from comken.core.table import Table
from comken.exceptions import ComkenError
from comken.runtime import dry_run

from src.result import cell_date, read_table, write_csv


class _Excel:
    """read_table だけを持つ、開いた Excel の代わり。"""

    def __init__(self, table: Table) -> None:
        self._table = table

    def read_table(self, name: str) -> Table:
        return self._table


@pytest.mark.parametrize(
    "value",
    [
        dt.datetime(2026, 1, 5, 9, 30),  # noqa: DTZ001  Excel の日時のセルはタイムゾーンを持たない
        dt.date(2026, 1, 5),
        "2026/01/05",
        "2026/1/5",
        "2026-01-05T03:00:00.000Z",
    ],
)
def test_cell_date_reads_dates_and_text(value) -> None:
    assert cell_date(value, "タスク", "列", 2) == dt.date(2026, 1, 5)


@pytest.mark.parametrize("value", ["", "未定", None, "2026/13/01"])
def test_cell_date_stops_on_non_date(value) -> None:
    with pytest.raises(ComkenError, match="3 行目"):
        cell_date(value, "タスク", "列", 3)


def test_read_table_stops_on_number_in_text_column() -> None:
    """連携キーが数値のセルだと先頭の 0 が消えているので止まる。"""
    excel = _Excel(Table(["Id", "LinkKey__c"], [{"Id": "a", "LinkKey__c": 12345678901}]))

    with pytest.raises(ComkenError, match="数値になっています"):
        read_table(excel, "タスク", ["Id", "LinkKey__c"], ["LinkKey__c"])


def test_read_table_stops_on_missing_column() -> None:
    excel = _Excel(Table(["Id"], [{"Id": "a"}]))

    with pytest.raises(ComkenError, match="LinkKey__c"):
        read_table(excel, "タスク", ["Id", "LinkKey__c"], [])


@pytest.mark.parametrize("mark_dry_run", [True, False])
def test_write_csv_in_dry_run(tmp_path, mark_dry_run) -> None:
    """dry-run でも書く。結果の CSV だけ、dry-run だと名前で分かるようにする。"""
    with dry_run(True):
        path = write_csv([{"列": "値"}], tmp_path, "結果", mark_dry_run=mark_dry_run)

    assert path is not None
    assert path.exists()
    assert ("_dry-run" in path.stem) == mark_dry_run


def test_write_csv_skips_empty(tmp_path) -> None:
    assert write_csv([], tmp_path, "結果") is None
    assert list(tmp_path.iterdir()) == []
