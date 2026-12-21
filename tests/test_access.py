"""案件とマスタの読み込み。"""

from pathlib import Path
from typing import cast

import pytest
from comken.core.table import Table
from comken.exceptions import ComkenError, TableColumnNotFoundError, TableDuplicateKeyError
from comken.toolbox.access import AccessDatabase

from src.access import Job, read_masters, to_jobs
from src.constants import ENABLED_MASTER, RECEIPT_KIND_DIGITS, TEAM_MASTER
from tests.fakes import FakeAccess, contractor_master


def _access() -> AccessDatabase:
    return cast(AccessDatabase, FakeAccess(Path("a.accdb")))


def _jobs(rows: list[dict[str, object]]) -> list[Job]:
    FakeAccess.reset(Table([], []))
    return to_jobs(Table(list(rows[0]) if rows else [], rows), read_masters(_access()))


def _row(**columns: object) -> dict[str, object]:
    return {
        "受付番号": "0123456789",
        "お客様ID": "C1",
        "工事委託会社": "委託A",
        "作業会社": "作業A",
        "施工班": "",
        "ルート局": "",
        "受付区分": "回線新規契約",
        "光テレビ要否": "否",
        "新旧区分コード": "1",
    } | columns


def test_team_in_job_wins_over_route() -> None:
    (job,) = _jobs([_row(施工班="班9", ルート局="局1")])

    assert job.team == "班9"


def test_blank_team_is_filled_from_route_and_unknown_route_stays_blank() -> None:
    first, second = _jobs([_row(ルート局="局1"), _row(受付番号="0123456780", ルート局="局X")])

    assert (first.team, second.team) == ("班1", "")


def test_numbers_from_access_are_normalized() -> None:
    (job,) = _jobs([_row(受付番号=123456789, お客様ID=1001)])

    assert (job.receipt_no, job.customer_id) == ("123456789", "1001")


def test_missing_column_stops() -> None:
    with pytest.raises(TableColumnNotFoundError, match="お客様ID"):
        _jobs([{"受付番号": "0123456789"}])


def test_empty_query_has_no_jobs() -> None:
    """0 件のときは Access から列名が取れないので、列が無いエラーにしない。"""
    assert _jobs([]) == []


def test_duplicate_key_in_master_stops() -> None:
    FakeAccess.reset(Table([], []))
    FakeAccess.set_master(TEAM_MASTER, {"局1": "班1", " 局1 ": "班2"})  # そろえると同じキー

    with pytest.raises(TableDuplicateKeyError):
        read_masters(_access())


@pytest.mark.parametrize(
    ("value", "works"),
    [("要", ["回線工事", "光テレビ"]), ("否", ["回線工事"]), (None, ["回線工事"])],
)
def test_tv_job_is_made_only_when_needed(value, works) -> None:
    assert [job.work_type_name for job in _jobs([_row(光テレビ要否=value)])] == works


def test_eleventh_digit_follows_receipt_kind(monkeypatch) -> None:
    monkeypatch.setitem(RECEIPT_KIND_DIGITS, "別の区分", "1")
    new_line, other, unknown = _jobs(
        [_row(), _row(受付区分="別の区分"), _row(受付区分="知らない区分")]
    )

    assert new_line.link_key == "012345678901"
    assert other.link_key == "012345678911"
    assert unknown.link_key == ""


def test_rows_differing_in_any_key_are_kept() -> None:
    """全部同じ行だけをまとめる。"""
    jobs = _jobs(
        [_row(), _row(), _row(お客様ID="C2"), _row(新旧区分コード="2"), _row(光テレビ要否="要")]
    )

    assert [(job.customer_id, job.old_new, job.work_type) for job in jobs] == [
        ("C1", "1", "1"),
        ("C2", "1", "1"),
        ("C1", "2", "1"),
        ("C1", "1", "2"),
    ]


@pytest.mark.parametrize(
    ("value", "is_enabled"),
    [(True, True), (False, False), (None, False)],
)
def test_enabled_flag_of_contractor(value, is_enabled) -> None:
    FakeAccess.reset(Table([], []))
    FakeAccess.tables[ENABLED_MASTER.table] = contractor_master({"委託A": (15, value)})

    assert ("委託A" not in read_masters(_access()).disabled_contractors) == is_enabled


@pytest.mark.parametrize("value", ["True", "有効", -1, 1])
def test_enabled_flag_must_be_yes_no(value) -> None:
    # 文字や数値で来たら、列の型が Yes/No 型ではないので止まる
    FakeAccess.reset(Table([], []))
    FakeAccess.tables[ENABLED_MASTER.table] = contractor_master({"委託A": (15, value)})

    with pytest.raises(ComkenError, match="Yes/No 型"):
        read_masters(_access())
