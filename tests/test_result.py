"""タスク作成・本アポ切替で共通の、結果の CSV と Excel の読み方。"""

import datetime as dt
from pathlib import Path

import pytest
from comken.core.table import Table
from comken.exceptions import ComkenError
from comken.runtime import dry_run

from src.result import cell_date, check_writable, csv_path, read_table, write_csv
from tests.fakes import opened_in_excel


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


def test_write_csv_overwrites_same_day(tmp_path) -> None:
    """同じ日は 1 つのファイルを上書きする。列が前の回と違っても書ける。"""
    first = write_csv([{"列": "1 回目"}], tmp_path, "結果")
    second = write_csv([{"別の列": "2 回目"}], tmp_path, "結果")

    assert first == second
    assert list(tmp_path.iterdir()) == [second]
    assert "2 回目" in second.read_text(encoding="utf-8-sig")
    assert "1 回目" not in second.read_text(encoding="utf-8-sig")


def test_write_csv_removes_same_day_file_when_empty(tmp_path) -> None:
    """行が 0 件の回は、その日の前の回のファイルを残さない（取り込み用を二重に取り込まない）。"""
    write_csv([{"列": "値"}], tmp_path, "取り込む")

    assert write_csv([], tmp_path, "取り込む") is None
    assert list(tmp_path.iterdir()) == []


def test_write_csv_keeps_other_days(tmp_path, monkeypatch) -> None:
    import src.result as result_module

    monkeypatch.setattr(result_module, "today", lambda: dt.date(2026, 12, 23))
    old = write_csv([{"列": "前の日"}], tmp_path, "結果")
    monkeypatch.setattr(result_module, "today", lambda: dt.date(2026, 12, 24))
    new = write_csv([{"列": "今日"}], tmp_path, "結果")

    assert old.name == "結果_20261223.csv"
    assert new.name == "結果_20261224.csv"
    assert old.exists()


def test_write_csv_says_close_when_file_is_open(tmp_path, monkeypatch) -> None:
    write_csv([{"列": "値"}], tmp_path, "結果")

    def locked(self, missing_ok=False):
        raise PermissionError(self)

    monkeypatch.setattr(Path, "unlink", locked)
    with pytest.raises(ComkenError, match="閉じて"):
        write_csv([{"列": "値"}], tmp_path, "結果")


def test_write_csv_stops_when_opened_in_excel(tmp_path) -> None:
    path = write_csv([{"列": "前の回"}], tmp_path, "結果")

    with opened_in_excel(path), pytest.raises(ComkenError, match="閉じて"):
        write_csv([{"列": "値"}], tmp_path, "結果")


def test_check_writable_stops_when_opened_in_excel(tmp_path) -> None:
    """Salesforce を変える前に、その日の CSV を上書きできないと分かって止まる。"""
    path = write_csv([{"列": "前の回"}], tmp_path, "結果")

    with opened_in_excel(path), pytest.raises(ComkenError, match="閉じて"):
        check_writable(tmp_path, "結果")


def test_check_writable_changes_nothing(tmp_path) -> None:
    """確かめるだけで、前の回のファイルも消さず、無いファイルも作らない。"""
    path = write_csv([{"列": "前の回"}], tmp_path, "結果")
    before = path.read_bytes()

    check_writable(tmp_path, "結果")
    check_writable(tmp_path, "ほかの結果")

    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


def test_check_writable_looks_at_dry_run_name(tmp_path) -> None:
    """dry-run の間は、dry-run の名前のファイルを確かめる（本番の結果を開いていても止まらない）。"""
    path = write_csv([{"列": "本番"}], tmp_path, "結果")

    with opened_in_excel(path), dry_run(True):
        check_writable(tmp_path, "結果")
        assert csv_path(tmp_path, "結果").name.endswith("_dry-run.csv")
