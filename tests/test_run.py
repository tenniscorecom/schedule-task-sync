"""run() 全体: 案件ごとの判定、タスクの作成、結果の CSV。

Access と Salesforce は tests/fakes.py の偽物に差し替える。
"""

import csv
import datetime as dt
import logging
import re
from pathlib import Path

import pytest
from comken import dry_run
from comken.core.config import Config
from comken.core.dates import today
from comken.core.table import Table
from comken.exceptions import ComkenError, SalesforceError, SalesforceInsertStoppedError
from comken.toolbox.csv import CSV

import src.decide as decide_module
import src.new_task as new_task_module
import src.run as run_module
import src.salesforce as salesforce_module
from src.access import COL_TV_NEED, LEAD_DAYS_MASTER, OLD_KEY, OWNER_MASTER
from src.decide import OUTCOMES, Outcome, Status
from src.result_list import Judgement
from src.run import run
from src.salesforce import (
    CUSTOMER_CODE,
    TASK_APPOINT_STATUS,
    TASK_BODY,
    TASK_CONTACT,
    TASK_KEY,
    TASK_OBJECT,
    TASK_OWNER,
    TASK_PRIORITY,
    TASK_RECORD_TYPE,
    TASK_STATUS,
    TASK_SUBJECT,
    TASK_WORK_COMPANY,
    TASK_WORK_CONTENTS,
)
from tests.fakes import (
    RECEIPT_QUERY,
    FakeAccess,
    FakeSalesforce,
    contractor_master,
    task,
    write_config,
    write_salesforce_excel,
)

CON1 = {"Id": "CON1", "CustomerCode": "C1"}


def job(
    receipt_no: str, customer_id: str, *, team: str = "班1", route: str = "", **columns: object
) -> dict[str, object]:
    """パススルークエリの 1 行。マスタにある値を既定にしてある。"""
    return {
        "受付番号": receipt_no,
        "お客様ID": customer_id,
        "工事委託会社": "委託A",
        "作業会社": "作業A",
        "施工班": team,
        "ルート局": route,
        COL_TV_NEED: "否",  # 回線工事だけ
    } | columns


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """出力先・Access・Salesforce・設定を差し替え、run() を呼んで判定を返す関数を渡す。"""
    monkeypatch.setattr(run_module, "AccessDatabase", FakeAccess)
    monkeypatch.setattr(run_module, "config", write_config(tmp_path))
    monkeypatch.setattr(new_task_module, "today", lambda: dt.date(2027, 1, 1))
    FakeAccess.reset(Table([], []))

    def _run(rows: list[dict[str, object]], salesforce: FakeSalesforce) -> list[Judgement]:
        FakeAccess.tables[RECEIPT_QUERY] = Table(list(rows[0]) if rows else [], rows)
        monkeypatch.setattr(run_module, "Solution", lambda **_: salesforce)
        return run()

    return _run


def _row(result: list[Judgement], receipt_no: str) -> Judgement:
    return next(row for row in result if row.job.receipt_no == receipt_no)


def _read_list(folder: Path) -> list[dict[str, str]]:
    (path,) = folder.glob("タスク作成結果_*.csv")
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def _status(result: list[Judgement], receipt_no: str) -> str:
    return _row(result, receipt_no).status


class TestMatchByLinkKey:
    def test_same_link_key_is_matched(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[task("T1", "012345678901", "C9")], contacts=[])
        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.MATCHED_BY_KEY
        assert salesforce.inserted == []

    def test_task_with_other_subject_does_not_count(self, setup) -> None:
        salesforce = FakeSalesforce(
            tasks=[task("T1", "012345678901", "C1", subject="電話コンサル")], contacts=[CON1]
        )
        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.CREATED
        task_soqls = [soql for soql in salesforce.soqls if f"FROM {TASK_OBJECT}" in soql]
        assert all(f"{TASK_SUBJECT} LIKE" not in soql for soql in task_soqls)

    def test_link_key_task_without_contact_is_not_created(self, setup) -> None:
        """新しく作ると同じ案件のタスクが 2 つになるので、作らずに人に直してもらう。"""
        salesforce = FakeSalesforce(
            tasks=[task("T1", "012345678901", "C1", contact="")], contacts=[CON1]
        )
        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.KEY_WITHOUT_CONTACT
        assert salesforce.inserted == []

    def test_one_linked_task_is_enough(self, setup) -> None:
        salesforce = FakeSalesforce(
            tasks=[
                task("T1", "012345678901", "C1"),
                task("T2", "012345678901", "C1", contact=""),
            ],
            contacts=[],
        )
        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.MATCHED_BY_KEY

    def test_receipt_numbers_keep_leading_zeros(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[task("T1", "001234567801", "C9")], contacts=[])
        result = setup([job("0012345678", "C1")], salesforce)

        assert _status(result, "0012345678") == Status.MATCHED_BY_KEY


class TestLineAndTv:
    """回線工事は必ず、光テレビは「光テレビ要否」が「要」のときだけタスクを作る。"""

    def test_both_tasks_are_created_when_tv_is_needed(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        setup([job("0123456789", "C1", 光テレビ要否="要")], salesforce)

        link_keys = [record[TASK_KEY] for _, record in salesforce.inserted]
        assert link_keys == ["012345678901", "012345678902"]

    def test_same_customer_id_is_asked_only_once(self, setup, monkeypatch) -> None:
        """回線と光テレビで同じお客様ID でも、コンタクトを 2 回取らない。

        200 件ずつに分けて問い合わせると、同じお客様ID が別の分割にまたがったとき
        同じコンタクトの Id が 2 回入り、「コンタクトが複数ある」になる。
        """
        monkeypatch.setattr(salesforce_module, "IN_BATCH_SIZE", 1)
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        result = setup([job("0123456789", "C1", 光テレビ要否="要")], salesforce)

        assert [row.status for row in result] == [Status.CREATED, Status.CREATED]
        assert len(salesforce.inserted) == 2

    def test_only_missing_one_is_created(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[task("T1", "012345678901", "C1")], contacts=[CON1])
        result = setup([job("0123456789", "C1", 光テレビ要否="要")], salesforce)

        assert [row.status for row in result] == [Status.MATCHED_BY_KEY, Status.CREATED]

    @pytest.mark.parametrize(
        ("subject", "line", "tv"),
        [
            ("日程調整依頼（〇〇／回線）", Status.MATCHED_BY_CUSTOMER, Status.CREATED),
            ("日程調整依頼（〇〇／光テレビ）", Status.CREATED, Status.MATCHED_BY_CUSTOMER),
            ("日程調整依頼(〇〇/光ﾃﾚﾋﾞ)", Status.CREATED, Status.MATCHED_BY_CUSTOMER),
            # 見分けられない件名があるときは、作らずに人に確かめてもらう
            ("日程調整依頼", Status.UNCLEAR_SUBJECT, Status.UNCLEAR_SUBJECT),
        ],
    )
    def test_task_without_link_key_is_told_apart_by_subject(self, setup, subject, line, tv) -> None:
        salesforce = FakeSalesforce(
            tasks=[task("T1", OLD_KEY, "C1", subject=subject)], contacts=[CON1]
        )
        result = setup([job("0123456789", "C1", 光テレビ要否="要")], salesforce)

        assert [row.status for row in result] == [line, tv]

    def test_clear_subject_wins_over_unclear_one(self, setup) -> None:
        tasks = [
            task("T1", OLD_KEY, "C1"),
            task("T2", OLD_KEY, "C1", subject="日程調整依頼（回線）"),
        ]
        result = setup([job("0123456789", "C1")], FakeSalesforce(tasks=tasks, contacts=[CON1]))

        assert (result[0].status, result[0].task_id) == (Status.MATCHED_BY_CUSTOMER, "T2")

    def test_created_tasks_are_found_by_link_key_next_time(self, setup) -> None:
        """作るタスクに連携キーを入れるので、やり直すと「作成済み（連携キー）」になる。"""
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        rows = [job("0123456789", "C1", 光テレビ要否="要")]
        setup(rows, salesforce)
        salesforce.tasks = [
            task(f"T{n}", record[TASK_KEY], "C1")
            for n, (_, record) in enumerate(salesforce.inserted)
        ]

        result = setup(rows, salesforce)

        assert [row.status for row in result] == [Status.MATCHED_BY_KEY, Status.MATCHED_BY_KEY]


class TestMatchByOldKey:
    def test_old_key_task_matches_by_its_customer_code(self, setup) -> None:
        salesforce = FakeSalesforce(
            tasks=[task("T1", OLD_KEY, "C1", subject="日程調整依頼（回線）")], contacts=[]
        )
        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.MATCHED_BY_CUSTOMER

    @pytest.mark.parametrize("key", ["", "99999999901", "999999999999", "01"])
    def test_other_keys_are_not_old_key(self, setup, key) -> None:
        """旧連携キーは 999999999901（9 が 10 桁 + 01）だけ。ほかはお客様ID で突き合わせない。"""
        salesforce = FakeSalesforce(
            tasks=[task("T1", key, "C1", subject="日程調整依頼（回線）")], contacts=[CON1]
        )
        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.CREATED

    def test_contact_customer_code_is_not_used_for_task(self, setup) -> None:
        """タスクのお客様ID はタスク自身のカスタマーコード。紐付いたコンタクトの値は見ない。"""
        salesforce = FakeSalesforce(
            tasks=[task("T1", OLD_KEY, "C9", subject="日程調整依頼（回線）", contact="CON1")],
            contacts=[CON1],
        )
        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.CREATED

    def test_task_linked_to_another_job_does_not_count(self, setup) -> None:
        """同じお客様でも、連携キーが正しく入ったタスクは別の案件のもの。"""
        salesforce = FakeSalesforce(tasks=[task("T1", "111111111101", "C1")], contacts=[CON1])
        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.CREATED


class TestConsultTask:
    """電話コンサルが動いているお客様には、日程調整依頼を作らない。"""

    def test_consult_in_progress_is_not_created(self, setup) -> None:
        salesforce = FakeSalesforce(
            tasks=[task("T1", OLD_KEY, "C1", subject="電話コンサル", status="対応中")],
            contacts=[CON1],
        )
        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.CONSULT_ACTIVE
        assert salesforce.inserted == []

    def test_empty_customer_id_does_not_match_task_without_contact(self, setup) -> None:
        """お客様ID が空の案件を、コンタクトの無いタスク（カスタマーコードも空）と取り違えない。"""
        salesforce = FakeSalesforce(
            tasks=[
                task("T1", "012345678902", "", subject="電話コンサル", contact="", status="対応中")
            ],
            contacts=[],
        )
        result = setup([job("0123456789", "")], salesforce)

        assert _status(result, "0123456789") == Status.NO_CONTACT

    def test_consult_with_same_link_key_is_not_created(self, setup) -> None:
        salesforce = FakeSalesforce(
            tasks=[task("T1", "012345678901", "C1", subject="電話コンサル", status="対応中")],
            contacts=[CON1],
        )
        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.CONSULT_ACTIVE

    @pytest.mark.parametrize("key", ["", "111111111101"])
    def test_consult_with_other_key_does_not_stop(self, setup, key) -> None:
        """同じお客様でも、連携キーが別の案件のものか空の電話コンサルは見ない。"""
        salesforce = FakeSalesforce(
            tasks=[task("T1", key, "C1", subject="電話コンサル", status="対応中")],
            contacts=[CON1],
        )
        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.CREATED

    def test_consult_not_started_is_not_created(self, setup) -> None:
        salesforce = FakeSalesforce(
            tasks=[task("T1", OLD_KEY, "C1", subject="電話コンサル", status="未着手")],
            contacts=[CON1],
        )
        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.CONSULT_ACTIVE
        assert salesforce.inserted == []

    def test_finished_consult_is_created(self, setup) -> None:
        """電話コンサルが片付いたお客様には、いつもどおり作る。"""
        salesforce = FakeSalesforce(
            tasks=[task("T1", OLD_KEY, "C1", subject="電話コンサル", status="完了")],
            contacts=[CON1],
        )
        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.CREATED

    def test_consult_of_another_customer_does_not_stop(self, setup) -> None:
        """別のお客様の電話コンサルは、この案件には影響しない。"""
        salesforce = FakeSalesforce(
            tasks=[task("T1", OLD_KEY, "C9", subject="電話コンサル", status="対応中")],
            contacts=[CON1, {"Id": "CON2", "CustomerCode": "C9"}],
        )
        result = setup([job("0123456789", "C1"), job("0123456780", "C9")], salesforce)

        assert _status(result, "0123456789") == Status.CREATED
        assert _status(result, "0123456780") == Status.CONSULT_ACTIVE

    def test_task_without_consult_in_subject_is_created(self, setup) -> None:
        """対応中のタスクでも、件名が電話コンサルでなければ作る。"""
        salesforce = FakeSalesforce(
            tasks=[task("T1", OLD_KEY, "C1", subject="工事の相談", status="対応中")],
            contacts=[CON1],
        )
        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.CREATED

    def test_existing_schedule_task_wins_over_consult(self, setup) -> None:
        """日程調整依頼が既にあるときはそちらを先に結論にする。"""
        salesforce = FakeSalesforce(
            tasks=[
                task("T1", "012345678901", "C1"),
                task("T2", OLD_KEY, "C1", subject="電話コンサル", status="対応中"),
            ],
            contacts=[CON1],
        )
        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.MATCHED_BY_KEY

    def test_consult_wins_over_disabled_contractor(self, setup) -> None:
        """マスタで無効より先に、電話コンサルの判定を出す。"""
        FakeAccess.tables[LEAD_DAYS_MASTER.table] = contractor_master({"委託A": (15, False)})
        salesforce = FakeSalesforce(
            tasks=[task("T1", OLD_KEY, "C1", subject="電話コンサル", status="対応中")],
            contacts=[CON1],
        )
        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.CONSULT_ACTIVE

    def test_reason_shows_subject_and_status(self, setup) -> None:
        salesforce = FakeSalesforce(
            tasks=[task("T1", OLD_KEY, "C1", subject="電話コンサル", status="対応中")],
            contacts=[CON1],
        )
        result = setup([job("0123456789", "C1")], salesforce)

        row = _row(result, "0123456789")
        assert row.reason == f"件名「{'電話コンサル'}」・状況「対応中」"
        assert row.task_id == "T1"


class TestCreateTask:
    def test_task_is_built_from_masters(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        result = setup([job("0123456789", "C1")], salesforce)

        assert salesforce.inserted == [
            (
                TASK_OBJECT,
                {
                    TASK_SUBJECT: "日程調整依頼（回線）",
                    TASK_KEY: "012345678901",
                    TASK_CONTACT: "CON1",
                    TASK_BODY: "アポを2027/01/16以降でお願いします。",
                    TASK_WORK_COMPANY: "WC1",
                    TASK_OWNER: "USER1",
                    TASK_STATUS: "未着手",
                    TASK_PRIORITY: "至急",
                    TASK_APPOINT_STATUS: "アポ未",
                    TASK_RECORD_TYPE: "RT1",
                    TASK_WORK_CONTENTS: "作業内容1",
                },
            )
        ]
        assert result[0].status == Status.CREATED
        assert result[0].task_id == "NEW1"

    def test_body_extra_follows_config(self, setup, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(
            run_module,
            "config",
            write_config(tmp_path, name="extra.ini", body_extra="5日開けて下さい。"),
        )
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        setup([job("0123456789", "C1")], salesforce)

        assert salesforce.inserted[0][1][TASK_BODY] == (
            "アポを2027/01/16以降でお願いします。5日開けて下さい。"
        )

    def test_work_contents_differ_by_work_type(self, setup) -> None:
        """作業内容の ID は、回線工事と光テレビで config.ini の別の値を入れる。"""
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        setup([job("0123456789", "C1", 光テレビ要否="要")], salesforce)

        assert [record[TASK_WORK_CONTENTS] for _, record in salesforce.inserted] == [
            "作業内容1",
            "作業内容2",
        ]

    def test_blank_team_is_filled_from_route(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        setup([job("0123456789", "C1", team="", route="局1")], salesforce)

        assert salesforce.inserted[0][1][TASK_OWNER] == "USER1"

    def test_blank_value_in_master_is_not_created(self, setup) -> None:
        """マスタの行はあっても ID が空なら、空の所有者で作らず「マスタに無い」にする。"""
        FakeAccess.set_master(OWNER_MASTER, {"班1": ""})
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        result = setup([job("0123456789", "C1")], salesforce)

        assert result[0].status == Status.NO_MASTER
        assert salesforce.inserted == []

    def test_value_missing_from_master_is_not_created(self, setup) -> None:
        FakeAccess.set_master(OWNER_MASTER, {"班2": "USER2"})
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        result = setup([job("0123456789", "C1")], salesforce)

        assert result[0].status == Status.NO_MASTER
        assert "施工班「班1」" in result[0].reason
        assert salesforce.inserted == []

    def test_lead_days_from_master(self, setup) -> None:
        FakeAccess.tables[LEAD_DAYS_MASTER.table] = contractor_master({"委託A": (31, True)})
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        setup([job("0123456789", "C1")], salesforce)

        assert salesforce.inserted[0][1][TASK_BODY].startswith("アポを2027/02/01以降")

    def test_no_or_many_contacts_are_not_created(self, setup) -> None:
        salesforce = FakeSalesforce(
            tasks=[],
            contacts=[{"Id": "CON1", "CustomerCode": "C2"}, {"Id": "CON2", "CustomerCode": "C2"}],
        )
        result = setup([job("0123456789", "C1"), job("0123456780", "C2")], salesforce)

        assert _status(result, "0123456789") == Status.NO_CONTACT
        assert _status(result, "0123456780") == Status.MANY_CONTACTS
        assert salesforce.inserted == []

    def test_rejected_task_is_reported_and_others_are_created(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1, {"Id": "CON2", "CustomerCode": "C2"}])
        salesforce.rejected_contacts = {"CON1"}
        result = setup([job("0123456789", "C1"), job("0123456780", "C2")], salesforce)

        rejected = _row(result, "0123456789")
        assert rejected.status == Status.REJECTED
        assert "FIELD_INTEGRITY_EXCEPTION" in rejected.reason
        assert _row(result, "0123456780").status == Status.CREATED

    def test_dry_run_does_not_create(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        with dry_run():
            result = setup([job("0123456789", "C1")], salesforce)

        assert result[0].status == Status.TO_CREATE
        assert result[0].task_id == ""

    def test_same_job_twice_creates_one_task(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        result = setup([job("0123456789", "C1"), job("0123456789", "C1")], salesforce)

        assert len(result) == 1
        assert len(salesforce.inserted) == 1


class TestNotCreatedByRule:
    """タスクが無くても作らない決まりの案件。もうあるタスクを先に調べるので、理由を見分けられる。"""

    def test_disabled_contractor_is_not_created(self, setup) -> None:
        FakeAccess.tables[LEAD_DAYS_MASTER.table] = contractor_master({"委託A": (15, False)})
        salesforce = FakeSalesforce(tasks=[task("T1", "012345678901", "C1")], contacts=[CON1])
        result = setup([job("0123456789", "C1"), job("0123456780", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.MATCHED_BY_KEY
        assert _status(result, "0123456780") == Status.DISABLED
        assert "委託A" in _row(result, "0123456780").reason
        assert salesforce.inserted == []

    def test_excluded_job_has_its_reason(self, setup, monkeypatch) -> None:
        monkeypatch.setattr(
            decide_module,
            "exclusion_reason",
            lambda job: "お客様の条件" if job.customer_id == "C1" else "",
        )
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1, {"Id": "CON2", "CustomerCode": "C2"}])
        result = setup([job("0123456789", "C1"), job("0123456780", "C2")], salesforce)

        assert _row(result, "0123456789").status == Status.EXCLUDED
        assert _row(result, "0123456789").reason == "お客様の条件"
        assert _status(result, "0123456780") == Status.CREATED

    def test_same_link_key_creates_one_task(self, setup) -> None:
        """お客様ID だけが違う行は連携キーが同じなので、タスクは 1 つだけ作る。"""
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1, {"Id": "CON2", "CustomerCode": "C2"}])
        result = setup([job("0123456789", "C1"), job("0123456789", "C2")], salesforce)

        assert [row.status for row in result] == [Status.CREATED, Status.SAME_KEY]
        assert len(salesforce.inserted) == 1


class TestResultList:
    def test_every_job_is_listed_with_outcome_and_reason(self, setup, tmp_path) -> None:
        salesforce = FakeSalesforce(
            tasks=[task("T1", "012345678901", "C9")],
            contacts=[CON1, {"Id": "CON2", "CustomerCode": "C2"}],
        )
        salesforce.rejected_contacts = {"CON1"}
        setup(
            [
                job("0123456789", "C1"),
                job("0123456780", "C1"),
                job("0123456781", "0003"),
                job("0123456782", "C2", 光テレビ要否="要"),
            ],
            salesforce,
        )

        rows = _read_list(tmp_path / "out")
        assert list(rows[0]) == ["お客様ID", "受付番号", "カテゴリー", "結果", "理由"]
        assert [(row["受付番号"], row["カテゴリー"], row["結果"]) for row in rows] == [
            ("0123456789", "回線工事", Outcome.NOT_NEEDED),
            ("0123456780", "回線工事", Outcome.REJECTED),
            ("0123456781", "回線工事", Outcome.NEEDS_CHECK),
            ("0123456782", "回線工事", Outcome.CREATED),
            ("0123456782", "光テレビ", Outcome.CREATED),
        ]
        assert rows[0]["理由"] == f"{Status.MATCHED_BY_KEY}：タスク T1"
        # 一部だけ断られたときは、Salesforce が返した理由を残す
        assert rows[1]["理由"] == f"{Status.REJECTED}：FIELD_INTEGRITY_EXCEPTION: 作れません"
        assert rows[2]["お客様ID"] == "0003"  # 先頭の 0 が消えない
        assert rows[4]["理由"] == f"{Status.CREATED}：タスク NEW2"

    def test_dry_run_writes_list(self, setup, tmp_path) -> None:
        """作る前に中身を確かめられるよう、dry-run でも CSV は書く。"""
        with dry_run():
            setup([job("0123456789", "C1")], FakeSalesforce(tasks=[], contacts=[CON1]))

        (row,) = _read_list(tmp_path / "out")
        assert (row["結果"], row["理由"]) == (Outcome.NOT_SENT, Status.TO_CREATE)

    def test_log_shows_counts_by_outcome(self, setup, caplog) -> None:
        salesforce = FakeSalesforce(tasks=[task("T1", "012345678901", "C9")], contacts=[CON1])
        with caplog.at_level(logging.INFO, logger=run_module.__name__):
            setup([job("0123456789", "C1"), job("0123456780", "C1")], salesforce)

        counts = [record.getMessage() for record in caplog.records if "[件数]" in record.message]
        assert f"[件数] {Outcome.CREATED}: 1 件" in counts
        assert f"[件数] {Outcome.NOT_NEEDED}: 1 件" in counts
        assert f"[件数] {Outcome.UNKNOWN}: 0 件" in counts
        # 案件 1 件ずつはログに出さない（CSV を見る）
        assert not any("0123456789" in record.getMessage() for record in caplog.records)


class TestStopped:
    """途中で止まっても、全部の案件の結果を CSV に残す。"""

    def _three_jobs(self, salesforce: FakeSalesforce) -> list[dict[str, object]]:
        salesforce.contacts = [{"Id": f"CON{n}", "CustomerCode": f"C{n}"} for n in (1, 2, 3)]
        return [job(f"012345678{n}", f"C{n}") for n in (1, 2, 3)]

    def test_disconnected_while_creating_is_unknown_and_not_resent(
        self, setup, tmp_path, monkeypatch
    ) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[])
        salesforce.batch_size = 1
        salesforce.disconnected_contacts = {"CON2"}

        with pytest.raises(SalesforceError, match="接続できません"):
            setup(self._three_jobs(salesforce), salesforce)

        rows = _read_list(tmp_path / "out")
        assert [row["結果"] for row in rows] == [
            Outcome.CREATED,
            Outcome.UNKNOWN,
            Outcome.NOT_SENT,
        ]
        assert "接続できません" in rows[1]["理由"]
        # 作れたか分からない案件は、この実行では送り直さない
        assert salesforce.sent == [["012345678101"], ["012345678201"]]

    def test_whole_request_refused_keeps_salesforce_reason(
        self, setup, tmp_path, monkeypatch
    ) -> None:
        """4xx は作られていないと分かるので、結果不明ではなく失敗にして理由を残す。"""
        salesforce = FakeSalesforce(tasks=[], contacts=[])
        salesforce.batch_size = 1
        salesforce.refused_contacts = {"CON2"}

        with pytest.raises(SalesforceInsertStoppedError, match="INVALID_FIELD"):
            setup(self._three_jobs(salesforce), salesforce)

        rows = _read_list(tmp_path / "out")
        assert [row["結果"] for row in rows] == [
            Outcome.CREATED,
            Outcome.REJECTED,
            Outcome.NOT_SENT,
        ]
        assert rows[1]["理由"] == f"{Status.REJECTED}：INVALID_FIELD: 項目"

    def test_stopped_while_judging_lists_every_job(self, setup, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(run_module, "CHUNK_SIZE", 1)
        salesforce = FakeSalesforce(tasks=[], contacts=[])
        salesforce.broken_customer_ids = {"C2"}

        with pytest.raises(SalesforceError):
            setup(self._three_jobs(salesforce), salesforce)

        rows = _read_list(tmp_path / "out")
        # 判定の前に止まったので、1 件目も作っていない（未送信）
        assert [row["結果"] for row in rows] == [
            Outcome.NOT_SENT,
            Outcome.NOT_JUDGED,
            Outcome.NOT_JUDGED,
        ]
        assert salesforce.sent == []

    def test_failed_csv_does_not_hide_original_error(self, setup, monkeypatch, caplog) -> None:
        def broken_write(*_: object) -> None:
            raise PermissionError("CSV を開いている")

        monkeypatch.setattr(run_module, "write_result_list", broken_write)
        salesforce = FakeSalesforce(tasks=[], contacts=[])
        salesforce.disconnected_contacts = {"CON1"}

        with pytest.raises(SalesforceError, match="接続できません"):
            setup(self._three_jobs(salesforce), salesforce)
        assert "CSV に書けませんでした" in caplog.text

    def test_every_status_has_outcome(self) -> None:
        statuses = {value for name, value in vars(Status).items() if name.isupper()}
        assert statuses == set(OUTCOMES)


class TestQueries:
    def test_queries_are_split_into_chunks(self, setup, monkeypatch) -> None:
        monkeypatch.setattr(run_module, "CHUNK_SIZE", 2)
        salesforce = FakeSalesforce(tasks=[], contacts=[])
        setup([job(f"000000000{index}", f"C{index}") for index in range(5)], salesforce)

        # 案件 2 件ずつ 3 回。1 回ごとに、連携キーの SOQL と旧連携キー（お客様ID）の SOQL の 2 つ
        assert len([soql for soql in salesforce.soqls if f"FROM {TASK_OBJECT}" in soql]) == 6

    def test_link_keys_are_split_to_keep_soql_short(self, setup, monkeypatch) -> None:
        """連携キーは IN_BATCH_SIZE 個ずつ別の SOQL にする（URL が長すぎて断られないように）。"""
        monkeypatch.setattr(salesforce_module, "IN_BATCH_SIZE", 2)
        salesforce = FakeSalesforce(tasks=[], contacts=[])
        setup([job(f"000000000{index}", f"C{index}") for index in range(5)], salesforce)

        key_soqls = [soql for soql in salesforce.soqls if f"{TASK_KEY} IN (" in soql]
        assert [soql.count("'000000000") for soql in key_soqls] == [2, 2, 1]
        # お客様ID の IN も、タスクとコンタクトの両方で同じ数ずつに分ける
        in_soqls = [soql for soql in salesforce.soqls if f"{CUSTOMER_CODE} IN (" in soql]
        assert [soql.count("'C") for soql in in_soqls] == [2, 2, 1, 2, 2, 1]

    def test_quote_in_customer_id_is_escaped(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[])
        setup([job("0123456789", "C'1")], salesforce)

        assert any("'C\\'1'" in soql for soql in salesforce.soqls)


def test_api_names_are_written_only_in_salesforce() -> None:
    """API 名を直すのは src/salesforce.py の先頭だけでよい（ほかのファイルに書いていない）。"""
    src = Path(run_module.__file__).parent
    names = set(
        re.findall(
            r'"(\w+__c|OwnerId|RecordTypeId)"', (src / "salesforce.py").read_text(encoding="utf-8")
        )
    )
    assert names
    for path in src.glob("*.py"):
        if path.name != "salesforce.py":
            text = path.read_text(encoding="utf-8")
            assert not [name for name in names if name in text], path.name


class TestSubjectSettings:
    """件名は config.ini の [SUBJECT] で変えられる。"""

    def test_new_subject_follows_config(self, setup, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(
            run_module,
            "config",
            write_config(tmp_path, name="subject.ini", new_subject="【至急】{日程調整}／{工事}"),
        )
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        setup([job("0123456789", "C1")], salesforce)

        assert [record[TASK_SUBJECT] for _, record in salesforce.inserted] == [
            "【至急】日程調整依頼／回線"
        ]

    def test_new_subject_without_words_stops(self, setup, tmp_path, monkeypatch) -> None:
        """件名に {工事} が無いと、次の実行で見分けられず同じタスクを毎回作るので止まる。"""
        monkeypatch.setattr(
            run_module,
            "config",
            write_config(tmp_path, name="subject.ini", new_subject="{日程調整}"),
        )
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])

        with pytest.raises(ComkenError, match=r"\[SUBJECT\] NEW"):
            setup([job("0123456789", "C1")], salesforce)
        assert salesforce.inserted == []


class TestStopsBeforeReadingAccess:
    """止まる原因は、Access を読む前に確かめる（読み終わってから止まると、やり直しになる）。"""

    def _access_must_not_open(self, monkeypatch) -> None:
        def fail(_path):
            raise AssertionError("止まる原因があるのに Access を開いた")

        monkeypatch.setattr(run_module, "AccessDatabase", fail)

    def test_salesforce_login_failure_stops_first(self, setup, monkeypatch) -> None:
        self._access_must_not_open(monkeypatch)

        def fail_login(**_):
            raise SalesforceError("ログインできませんでした")

        monkeypatch.setattr(run_module, "Solution", fail_login)

        with pytest.raises(SalesforceError, match="ログイン"):
            run()

    def test_empty_record_type_id_stops_first(self, setup, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(
            run_module, "config", write_config(tmp_path, name="ids.ini", record_type_id="")
        )
        self._access_must_not_open(monkeypatch)

        with pytest.raises(ComkenError, match="RECORD_TYPE_ID"):
            run()

    def test_bad_excel_stops_first(self, setup, tmp_path, monkeypatch) -> None:
        path = write_salesforce_excel(
            tmp_path / "salesforce.xlsx", [], [], task_columns=["Id", "LinkKey__c"]
        )
        monkeypatch.setattr(
            run_module,
            "config",
            write_config(tmp_path, name="excel.ini", read_from_excel="true", excel_path=str(path)),
        )
        self._access_must_not_open(monkeypatch)

        with pytest.raises(ComkenError, match="見出しがありません"):
            run()

    def test_body_extra_with_slash_stops_first(self, setup, tmp_path, monkeypatch) -> None:
        """追加文に「/」が入ると、値が Path になって本文が壊れるので、Access を読む前に止める。"""
        monkeypatch.setattr(
            run_module,
            "config",
            write_config(tmp_path, name="extra.ini", body_extra="平日/祝日"),
        )
        self._access_must_not_open(monkeypatch)

        with pytest.raises(ComkenError, match="BODY_EXTRA"):
            run()


class TestCreatedDays:
    """作成日が TASK_CREATED_DAYS 日より前のタスクは、無いものとして扱う。"""

    def test_old_task_is_ignored_and_created_again(self, setup) -> None:
        old = (today() - dt.timedelta(days=31)).isoformat()
        salesforce = FakeSalesforce(
            tasks=[task("T1", "012345678901", "C1", created=old)], contacts=[CON1]
        )

        result = setup([job("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.CREATED

    @pytest.mark.parametrize("value", ["0", "abc", "true"])
    def test_bad_days_stops(self, setup, tmp_path, monkeypatch, value) -> None:
        monkeypatch.setattr(
            run_module, "config", write_config(tmp_path, name="days.ini", created_days=value)
        )
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])

        with pytest.raises(ComkenError, match="TASK_CREATED_DAYS"):
            setup([job("0123456789", "C1")], salesforce)
        assert salesforce.inserted == []


class TestReadFromExcel:
    """本番の API がまだ使えない間は、Excel から読み、作るタスクは取り込み用の CSV に書く。"""

    def _use_excel(self, tmp_path, monkeypatch, tasks, contacts, **kwargs) -> None:
        path = write_salesforce_excel(tmp_path / "salesforce.xlsx", tasks, contacts, **kwargs)
        monkeypatch.setattr(
            run_module,
            "config",
            write_config(tmp_path, name="excel.ini", read_from_excel="true", excel_path=str(path)),
        )

    def test_judges_from_excel_without_salesforce(self, setup, tmp_path, monkeypatch) -> None:
        self._use_excel(
            tmp_path,
            monkeypatch,
            tasks=[
                task("T1", "012345678901", "C1"),
                task("T2", OLD_KEY, "C2", subject="日程調整依頼（回線）"),
                task("T3", OLD_KEY, "C4", subject="電話コンサル", status="対応中"),
            ],
            contacts=[CON1, {"Id": "CON3", "CustomerCode": "C3"}],
        )
        salesforce = FakeSalesforce(tasks=[], contacts=[])
        result = setup(
            [
                job("0123456789", "C1"),
                job("1111111111", "C2"),
                job("2222222222", "C3"),
                job("3333333333", "C4"),
            ],
            salesforce,
        )

        assert _status(result, "0123456789") == Status.MATCHED_BY_KEY
        assert _status(result, "1111111111") == Status.MATCHED_BY_CUSTOMER
        assert _status(result, "2222222222") == Status.TO_CREATE
        assert _status(result, "3333333333") == Status.CONSULT_ACTIVE
        # Salesforce には繋がない（聞かない・作らない）
        assert salesforce.soqls == []
        assert salesforce.inserted == []

    def test_old_task_in_excel_is_ignored(self, setup, tmp_path, monkeypatch) -> None:
        """Excel から読むときも、作成日が TASK_CREATED_DAYS 日より前のタスクは見ない。"""
        old = (today() - dt.timedelta(days=31)).isoformat() + "T03:00:00.000Z"
        self._use_excel(
            tmp_path,
            monkeypatch,
            tasks=[task("T1", "012345678901", "C1", created=old)],
            contacts=[CON1],
        )

        result = setup([job("0123456789", "C1")], FakeSalesforce(tasks=[], contacts=[]))

        assert _status(result, "0123456789") == Status.TO_CREATE

    def test_tasks_to_create_are_written_for_web_import(self, setup, tmp_path, monkeypatch) -> None:
        self._use_excel(tmp_path, monkeypatch, tasks=[], contacts=[CON1])
        setup(
            [job("0123456789", "C1"), job("1111111111", "C9")],
            FakeSalesforce(tasks=[], contacts=[]),
        )

        (path,) = (tmp_path / "out").glob("取り込むタスク_*.csv")
        with CSV(path, read_only=True) as csv:
            rows = csv.read().to_rows()
        # 作る案件の 1 件だけ（コンタクトが無い案件は入らない）
        assert [(row[TASK_KEY], row[TASK_SUBJECT], row[TASK_CONTACT]) for row in rows] == [
            ("012345678901", "日程調整依頼（回線）", "CON1")
        ]

    def test_missing_column_stops(self, setup, tmp_path, monkeypatch) -> None:
        self._use_excel(tmp_path, monkeypatch, tasks=[], contacts=[], task_columns=["Id", TASK_KEY])

        with pytest.raises(ComkenError, match=r"タスク.*見出しがありません"):
            setup([job("0123456789", "C1")], FakeSalesforce(tasks=[], contacts=[]))

    def test_import_list_is_written_in_dry_run(self, setup, tmp_path, monkeypatch) -> None:
        """取り込む CSV は dry-run でも書く（作らずに中身を確かめるため）。"""
        self._use_excel(tmp_path, monkeypatch, tasks=[], contacts=[CON1])

        with dry_run():
            setup([job("0123456789", "C1")], FakeSalesforce(tasks=[], contacts=[]))

        (path,) = (tmp_path / "out").glob("取り込むタスク_*.csv")
        with CSV(path, read_only=True) as csv:
            rows = csv.read().to_rows()
        assert [(row[TASK_KEY], row[TASK_SUBJECT], row[TASK_CONTACT]) for row in rows] == [
            ("012345678901", "日程調整依頼（回線）", "CON1")
        ]


class TestReviewFixes:
    @pytest.mark.parametrize("receipt_no", ["123456789", "01234567890", "01234567A9"])
    def test_receipt_no_not_10_digits_is_not_created(self, setup, receipt_no) -> None:
        """数字 10 桁でない受付番号は、作っても次の実行で見つけられず毎回作るので、作らない。"""
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        result = setup([job(receipt_no, "C1")], salesforce)

        assert _status(result, receipt_no) == Status.BAD_RECEIPT_NO
        assert salesforce.inserted == []

    def test_numeric_cell_in_excel_stops(self, setup, tmp_path, monkeypatch) -> None:
        """Excel の連携キーが数値だと先頭の 0 が消えて見つけられないので、止まる。"""
        tasks = [task("T1", "012345678901", "C1")]
        tasks[0]["Key"] = 12345678901  # type: ignore[assignment]  # 数値のセル
        path = write_salesforce_excel(tmp_path / "salesforce.xlsx", tasks, [CON1])
        monkeypatch.setattr(
            run_module,
            "config",
            write_config(tmp_path, name="excel.ini", read_from_excel="true", excel_path=str(path)),
        )

        with pytest.raises(ComkenError, match="数値になっています"):
            setup([job("0123456789", "C1")], FakeSalesforce(tasks=[], contacts=[]))

    def test_empty_subject_word_stops(self, setup, tmp_path, monkeypatch) -> None:
        """件名の言葉が空だと、どの件名にも含まれるとみなされるので止まる。"""
        path = tmp_path / "empty.ini"
        text = (tmp_path / "config.ini").read_text(encoding="utf-8")  # setup が書いたもの
        path.write_text(text.replace("TV = 光テレビ", "TV ="), encoding="utf-8")
        monkeypatch.setattr(run_module, "config", Config(path))

        with pytest.raises(ComkenError, match=r"\[SUBJECT\] TV が空"):
            setup([job("0123456789", "C1")], FakeSalesforce(tasks=[], contacts=[CON1]))
