"""案件とマスタの読み込み。"""

from pathlib import Path
from typing import cast

import pytest
from comken.core.table import Table
from comken.exceptions import TableColumnNotFoundError, TableDuplicateKeyError
from comken.toolbox.access import AccessDatabase

import src.access as access_module
from src.access import TEAM_MASTER, Job, read_masters, to_jobs
from tests.fakes import FakeAccess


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
        "工事区分": "1",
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


def test_jobs_not_target_are_dropped(monkeypatch) -> None:
    monkeypatch.setattr(access_module, "is_target", lambda job: job.customer_id != "C2")

    jobs = _jobs([_row(), _row(受付番号="0123456780", お客様ID="C2")])

    assert [job.customer_id for job in jobs] == ["C1"]
