"""案件のクエリの読み込み（マスタの値もクエリで引いてある）。"""

import pytest
from comken.core.table import Table
from comken.exceptions import ComkenError, TableColumnNotFoundError

from src.create.access import Job, to_jobs


def _jobs(rows: list[dict[str, object]]) -> list[Job]:
    return to_jobs(Table(list(rows[0]) if rows else [], rows))


def _row(**columns: object) -> dict[str, object]:
    return {
        "受付番号": "0123456789",
        "お客様ID": "C1",
        "工事委託会社": "委託A",
        "施工担当班": "班1",
        "管轄支店": "支店1",
        "光テレビ要否": "否",
        "日数": 15,
        "有効": True,
        "作業会社ID": "WC1",
        "所有者ID": "USER1",
    } | columns


def test_values_from_masters_are_kept() -> None:
    (job,) = _jobs([_row()])

    assert (job.lead_days, job.enabled, job.work_company_id, job.owner_id) == (
        15,
        True,
        "WC1",
        "USER1",
    )
    assert job.conflict == ""


def test_numbers_from_access_are_normalized() -> None:
    (job,) = _jobs([_row(受付番号=123456789, お客様ID=1001, 日数="15")])

    assert (job.receipt_no, job.customer_id, job.lead_days) == ("123456789", "1001", 15)


def test_blank_master_values_mean_not_in_master() -> None:
    """結合でマスタに行が無いと、値は空（Access の Null は空文字で届く）。"""
    (job,) = _jobs([_row(日数="", 有効="", 作業会社ID="", 所有者ID="")])

    assert (job.lead_days, job.enabled, job.work_company_id, job.owner_id) == (None, None, "", "")


def test_missing_column_stops() -> None:
    with pytest.raises(TableColumnNotFoundError, match="作業会社ID"):
        _jobs([{name: value for name, value in _row().items() if name != "作業会社ID"}])


def test_empty_query_has_no_jobs() -> None:
    """0 件のときは Access から列名が取れないので、列が無いエラーにしない。"""
    assert _jobs([]) == []


@pytest.mark.parametrize(
    ("value", "works"),
    [("要", ["回線工事", "光テレビ"]), ("否", ["回線工事"]), (None, ["回線工事"])],
)
def test_tv_job_is_made_only_when_needed(value, works) -> None:
    assert [job.work_type_name for job in _jobs([_row(光テレビ要否=value)])] == works


def test_link_key_is_receipt_no_zero_and_work_type() -> None:
    """連携キーは受付番号 10 桁 + 0 + 工事（回線 1・光テレビ 2）。"""
    line, tv = _jobs([_row(光テレビ要否="要")])

    assert (line.link_key, tv.link_key) == ("012345678901", "012345678902")


def test_rows_differing_in_any_key_are_kept() -> None:
    """受付番号・工事・お客様ID が全部同じ行だけをまとめる。"""
    jobs = _jobs([_row(), _row(), _row(お客様ID="C2"), _row(光テレビ要否="要")])

    assert [(job.customer_id, job.work_type) for job in jobs] == [
        ("C1", "1"),
        ("C2", "1"),
        ("C1", "2"),
    ]
    assert all(job.conflict == "" for job in jobs)


def test_same_job_with_different_values_is_marked() -> None:
    """マスタに同じキーが 2 行あると、同じ案件の行で値が食い違う。食い違った列を残す。"""
    jobs = _jobs(
        [
            _row(作業会社ID="WC1"),
            _row(作業会社ID="WC2", 有効=False),
            _row(受付番号="0123456780"),
        ]
    )

    assert [job.conflict for job in jobs] == ["有効・作業会社ID", ""]
    # 値は先の行のまま
    assert jobs[0].work_company_id == "WC1"


def test_tv_need_alone_does_not_conflict() -> None:
    """光テレビ要否だけが違う行は、回線工事の案件としては同じなので、食い違いにしない。"""
    line, tv = _jobs([_row(光テレビ要否="否"), _row(光テレビ要否="要")])

    assert (line.work_type_name, line.conflict) == ("回線工事", "")
    assert (tv.work_type_name, tv.conflict) == ("光テレビ", "")


def test_lead_days_must_be_a_number() -> None:
    """「日数」が数でない値のとき、どの会社かも分かる形で止まる。"""
    with pytest.raises(ComkenError, match="委託A"):
        _jobs([_row(日数="15日")])


@pytest.mark.parametrize(("value", "expected"), [(True, True), (False, False), (None, None)])
def test_enabled_flag_of_contractor(value, expected) -> None:
    (job,) = _jobs([_row(有効=value)])

    assert job.enabled is expected


@pytest.mark.parametrize("value", ["True", "有効", -1, 1])
def test_enabled_flag_must_be_yes_no(value) -> None:
    # 文字や数値で来たら、列の型が Yes/No 型ではないので止まる
    with pytest.raises(ComkenError, match="Yes/No 型"):
        _jobs([_row(有効=value)])
