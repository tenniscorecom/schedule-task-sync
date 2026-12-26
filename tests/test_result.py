"""タスク作成・本アポ切替で共通の、結果の CSV と、config.ini の文に値を入れるところ。"""

import datetime as dt
from pathlib import Path

import pytest
from comken.exceptions import ComkenError
from comken.runtime import dry_run
from comken.toolbox.csv import CSV

from src.result import check_writable, csv_path, write_csv
from src.text import fill
from tests.fakes import opened_in_excel


def test_fill_puts_values() -> None:
    filled = fill("アポを{日付}以降で", "[NEW_TASK] BODY", 日付="2027/01/16")

    assert filled == "アポを2027/01/16以降で"


@pytest.mark.parametrize("template", ["アポを{日}以降で", "アポを{}以降で", "アポを{日付以降で"])
def test_fill_stops_on_bad_braces(template) -> None:
    with pytest.raises(ComkenError, match=r"(?s)\[NEW_TASK\] BODY.*\{日付\} だけ"):
        fill(template, "[NEW_TASK] BODY", 日付="2027/01/16")


def test_fill_stops_on_path() -> None:
    """「/」を含む値は設定の読み込みで Path になるので、文として使えないと知らせる。"""
    with pytest.raises(ComkenError, match="「/」"):
        fill(Path("回線/光テレビ"), "[NEW_TASK] BODY", 日付="2027/01/16")


def test_write_csv_writes_columns_of_every_row(tmp_path) -> None:
    """行ごとに列が違っても、全部の行の列を書く（1 行目に無い列も消えない）。無い値は空。"""
    path = write_csv([{"A": "1"}, {"A": "2", "B": "x"}], tmp_path, "結果")

    assert path is not None
    with CSV(path, read_only=True) as csv:
        assert csv.read().to_rows() == [{"A": "1", "B": ""}, {"A": "2", "B": "x"}]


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
