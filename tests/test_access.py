"""案件とマスタの読み込み。"""

from pathlib import Path
from typing import cast

import pytest
from comken.core.table import Table
from comken.exceptions import TableColumnNotFoundError, TableDuplicateKeyError
from comken.toolbox.access import AccessDatabase

import src.access as access_module
from src.access import ENABLED_MASTER, TEAM_MASTER, Job, read_masters, to_jobs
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
    job, _ = _jobs([_row(施工班="班9", ルート局="局1")])

    assert job.team == "班9"


def test_blank_team_is_filled_from_route_and_unknown_route_stays_blank() -> None:
    first, _, second, _ = _jobs([_row(ルート局="局1"), _row(受付番号="0123456780", ルート局="局X")])

    assert (first.team, second.team) == ("班1", "")


def test_numbers_from_access_are_normalized() -> None:
    job, _ = _jobs([_row(受付番号=123456789, お客様ID=1001)])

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


def test_one_row_becomes_line_and_tv_jobs() -> None:
    """光テレビが不要な行も捨てない（不要だった理由を結果のリストに出すため）。"""
    jobs = _jobs([_row(光テレビ要否="否")])

    assert [(job.work_type_name, job.is_needed) for job in jobs] == [
        ("回線工事", True),
        ("光テレビ", False),
    ]


@pytest.mark.parametrize(("value", "is_needed"), [("要", True), ("否", False), (None, False)])
def test_tv_is_needed_only_when_marked(value, is_needed) -> None:
    line, tv = _jobs([_row(光テレビ要否=value)])

    assert line.is_needed
    assert tv.is_needed == is_needed


def test_eleventh_digit_follows_receipt_kind(monkeypatch) -> None:
    monkeypatch.setitem(access_module.RECEIPT_KIND_DIGITS, "別の区分", "1")
    new_line, _, other, _, unknown, _ = _jobs(
        [_row(), _row(受付区分="別の区分"), _row(受付区分="知らない区分")]
    )

    assert new_line.link_key == "012345678901"
    assert other.link_key == "012345678911"
    assert unknown.link_key == ""


def test_rows_differing_in_any_key_are_kept() -> None:
    """全部同じ行だけをまとめる。光テレビ要否だけが違う行では、回線工事は 1 件になる。"""
    jobs = _jobs(
        [_row(), _row(), _row(お客様ID="C2"), _row(新旧区分コード="2"), _row(光テレビ要否="要")]
    )

    assert [(job.customer_id, job.old_new, job.work_type, job.tv_need) for job in jobs] == [
        ("C1", "1", "1", ""),
        ("C1", "1", "2", "否"),
        ("C2", "1", "1", ""),
        ("C2", "1", "2", "否"),
        ("C1", "2", "1", ""),
        ("C1", "2", "2", "否"),
        ("C1", "1", "2", "要"),
    ]


@pytest.mark.parametrize(
    ("value", "is_enabled"),
    [(True, True), (-1, True), ("有効", True), (False, False), ("無効", False), (None, False)],
)
def test_enabled_flag_of_contractor(value, is_enabled) -> None:
    FakeAccess.reset(Table([], []))
    FakeAccess.tables[ENABLED_MASTER.table] = contractor_master({"委託A": (15, value)})

    assert ("委託A" not in read_masters(_access()).disabled_contractors) == is_enabled
