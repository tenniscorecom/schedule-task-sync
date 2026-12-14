"""run() 全体: 受付ごとの判定、タスクの作成、作れなかった受付の CSV。

Access と Salesforce は tests/fakes.py の偽物に差し替える。
"""

import datetime as dt
import re
from pathlib import Path

import pytest
from comken import Config, dry_run
from comken.core.table import Table
from comken.toolbox.csv import CSV

import src.new_task as new_task_module
import src.run as run_module
from src.access import COL_WORK_TYPE, LEAD_DAYS_MASTER, OWNER_MASTER, RECEIPT_QUERY
from src.decide import Status
from src.run import Judgement, run
from src.salesforce import (
    TASK_BODY,
    TASK_CONTACT,
    TASK_KEY,
    TASK_OBJECT,
    TASK_OWNER,
    TASK_SUBJECT,
    TASK_WORK_COMPANY,
)
from tests.fakes import SUBJECT, FakeAccess, FakeSalesforce, task

CON1 = {"Id": "CON1", "CustomerCode": "C1"}


def receipt(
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
        COL_WORK_TYPE: "1",  # 回線工事
    } | columns


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """config・Access・Salesforce を差し替え、run() を呼んで判定を返す関数を渡す。"""
    config_path = tmp_path / "config.ini"
    config_path.write_text(
        f"[FILES]\nACCESS_PATH = {tmp_path / 'a.accdb'}\nOUTPUT_FOLDER = {tmp_path / 'out'}\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(run_module, "config", Config(config_path))
    monkeypatch.setattr(run_module, "AccessDatabase", FakeAccess)
    monkeypatch.setattr(new_task_module, "today", lambda: dt.date(2027, 1, 1))
    FakeAccess.reset(Table([], []))

    def _run(rows: list[dict[str, object]], salesforce: FakeSalesforce) -> list[Judgement]:
        FakeAccess.tables[RECEIPT_QUERY] = Table(list(rows[0]) if rows else [], rows)
        monkeypatch.setattr(run_module, "SALESFORCE_SITE", lambda **_: salesforce)
        return run()

    return _run


def _row(result: list[Judgement], receipt_no: str) -> Judgement:
    return next(row for row in result if row.receipt.receipt_no == receipt_no)


def _status(result: list[Judgement], receipt_no: str) -> str:
    return _row(result, receipt_no).status


class TestMatchByLinkKey:
    def test_same_link_key_is_matched(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[task("T1", "012345678901", "C9")], contacts=[])
        result = setup([receipt("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.MATCHED_BY_KEY
        assert salesforce.inserted == []

    def test_task_with_other_subject_does_not_count(self, setup) -> None:
        salesforce = FakeSalesforce(
            tasks=[task("T1", "012345678901", "C1", subject="電話コンサル")], contacts=[CON1]
        )
        result = setup([receipt("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.CREATED
        task_soqls = [soql for soql in salesforce.soqls if f"FROM {TASK_OBJECT}" in soql]
        assert all(f"{TASK_SUBJECT} LIKE" not in soql for soql in task_soqls)

    def test_link_key_task_without_contact_is_not_created(self, setup) -> None:
        """新しく作ると同じ受付のタスクが 2 つになるので、作らずに人に直してもらう。"""
        salesforce = FakeSalesforce(
            tasks=[task("T1", "012345678901", "C1", contact="")], contacts=[CON1]
        )
        result = setup([receipt("0123456789", "C1")], salesforce)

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
        result = setup([receipt("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.MATCHED_BY_KEY

    def test_receipt_numbers_keep_leading_zeros(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[task("T1", "001234567801", "C9")], contacts=[])
        result = setup([receipt("0012345678", "C1")], salesforce)

        assert _status(result, "0012345678") == Status.MATCHED_BY_KEY


class TestWorkType:
    """連携キーの 12 桁目は工事区分（1: 回線工事、2: 光テレビ）。区分ごとにタスクを作る。"""

    def test_other_work_type_of_same_receipt_is_created(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[task("T1", "012345678901", "C1")], contacts=[CON1])
        result = setup(
            [receipt("0123456789", "C1"), receipt("0123456789", "C1", 工事区分="2")], salesforce
        )

        assert [row.status for row in result] == [Status.MATCHED_BY_KEY, Status.CREATED]
        assert [record[TASK_KEY] for _, record in salesforce.inserted] == ["012345678902"]

    def test_stb_is_not_read(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        result = setup([receipt("0123456789", "C1", 工事区分="3")], salesforce)

        assert result == []
        assert salesforce.inserted == []

    def test_created_task_is_found_by_link_key_next_time(self, setup) -> None:
        """作るタスクに連携キーを入れるので、やり直すと「作成済み（連携キー）」になる。"""
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        setup([receipt("0123456789", "C1", 工事区分="2")], salesforce)
        (_, record) = salesforce.inserted[0]
        salesforce.tasks = [task("T1", record[TASK_KEY], "C1")]

        result = setup([receipt("0123456789", "C1", 工事区分="2")], salesforce)

        assert result[0].status == Status.MATCHED_BY_KEY

    def test_failures_csv_has_work_type(self, setup, tmp_path) -> None:
        setup([receipt("0123456789", "C1", 工事区分="2")], FakeSalesforce(tasks=[], contacts=[]))

        (path,) = (tmp_path / "out").glob("*.csv")
        with CSV(path) as csv_file:
            assert csv_file.read().to_rows()[0]["工事区分"] == "光テレビ"


class TestMatchByCustomerID:
    @pytest.mark.parametrize("key", ["", "999999999999", "9999999999", "01"])
    def test_task_with_unusable_link_key_matches_by_customer_id(self, setup, key) -> None:
        salesforce = FakeSalesforce(tasks=[task("T1", key, "C1")], contacts=[])
        result = setup([receipt("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.MATCHED_BY_CUSTOMER

    def test_task_linked_to_another_receipt_does_not_count(self, setup) -> None:
        """同じお客様でも、連携キーが正しく入ったタスクは別の受付のもの。"""
        salesforce = FakeSalesforce(tasks=[task("T1", "111111111101", "C1")], contacts=[CON1])
        result = setup([receipt("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.CREATED


class TestCreateTask:
    def test_task_is_built_from_masters(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        result = setup([receipt("0123456789", "C1")], salesforce)

        assert salesforce.inserted == [
            (
                TASK_OBJECT,
                {
                    TASK_SUBJECT: SUBJECT,
                    TASK_KEY: "012345678901",
                    TASK_CONTACT: "CON1",
                    TASK_BODY: "1月16日以降にアポを取ってください。",
                    TASK_WORK_COMPANY: "WC1",
                    TASK_OWNER: "USER1",
                },
            )
        ]
        assert result[0].status == Status.CREATED
        assert result[0].task_id == "NEW1"

    def test_blank_team_is_filled_from_route(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        setup([receipt("0123456789", "C1", team="", route="局1")], salesforce)

        assert salesforce.inserted[0][1][TASK_OWNER] == "USER1"

    def test_value_missing_from_master_is_not_created(self, setup) -> None:
        FakeAccess.set_master(OWNER_MASTER, {"班2": "USER2"})
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        result = setup([receipt("0123456789", "C1")], salesforce)

        assert result[0].status == Status.NO_MASTER
        assert "施工班「班1」" in result[0].reason
        assert salesforce.inserted == []

    def test_lead_days_from_master(self, setup) -> None:
        FakeAccess.set_master(LEAD_DAYS_MASTER, {"委託A": 31})
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        setup([receipt("0123456789", "C1")], salesforce)

        assert salesforce.inserted[0][1][TASK_BODY].startswith("2月1日以降")

    def test_no_or_many_contacts_are_not_created(self, setup) -> None:
        salesforce = FakeSalesforce(
            tasks=[],
            contacts=[{"Id": "CON1", "CustomerCode": "C2"}, {"Id": "CON2", "CustomerCode": "C2"}],
        )
        result = setup([receipt("0123456789", "C1"), receipt("0123456780", "C2")], salesforce)

        assert _status(result, "0123456789") == Status.NO_CONTACT
        assert _status(result, "0123456780") == Status.MANY_CONTACTS
        assert salesforce.inserted == []

    def test_rejected_task_is_reported_and_others_are_created(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1, {"Id": "CON2", "CustomerCode": "C2"}])
        salesforce.rejected_contacts = {"CON1"}
        result = setup([receipt("0123456789", "C1"), receipt("0123456780", "C2")], salesforce)

        rejected = _row(result, "0123456789")
        assert rejected.status == Status.FAILED
        assert "FIELD_INTEGRITY_EXCEPTION" in rejected.reason
        assert _row(result, "0123456780").status == Status.CREATED

    def test_dry_run_does_not_create(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        with dry_run():
            result = setup([receipt("0123456789", "C1")], salesforce)

        assert result[0].status == Status.TO_CREATE
        assert result[0].task_id == ""

    def test_same_receipt_twice_creates_one_task(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[CON1])
        result = setup([receipt("0123456789", "C1"), receipt("0123456789", "C1")], salesforce)

        assert len(result) == 1
        assert len(salesforce.inserted) == 1


class TestFailuresCsv:
    def test_receipts_to_fix_are_written(self, setup, tmp_path) -> None:
        salesforce = FakeSalesforce(tasks=[task("T1", "012345678901", "C9")], contacts=[CON1])
        salesforce.rejected_contacts = {"CON1"}
        setup(
            [
                receipt("0123456789", "C1"),  # 作成済み → 書かない
                receipt("0123456780", "C1"),  # 断られた
                receipt("0123456781", "C3"),  # コンタクトが無い
            ],
            salesforce,
        )

        (path,) = (tmp_path / "out").glob("作れなかった受付_*.csv")
        with CSV(path) as csv_file:
            rows = csv_file.read().to_rows()
        assert [(row["受付番号"], row["判定"]) for row in rows] == [
            ("0123456780", Status.FAILED),
            ("0123456781", Status.NO_CONTACT),
        ]

    def test_nothing_to_fix_writes_no_file(self, setup, tmp_path) -> None:
        setup([receipt("0123456789", "C1")], FakeSalesforce(tasks=[], contacts=[CON1]))

        assert not (tmp_path / "out").exists()


class TestQueries:
    def test_queries_are_split_into_chunks(self, setup, monkeypatch) -> None:
        monkeypatch.setattr(run_module, "CHUNK_SIZE", 2)
        salesforce = FakeSalesforce(tasks=[], contacts=[])
        setup([receipt(f"000000000{index}", f"C{index}") for index in range(5)], salesforce)

        assert len([soql for soql in salesforce.soqls if f"FROM {TASK_OBJECT}" in soql]) == 3

    def test_quote_in_customer_id_is_escaped(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[])
        setup([receipt("0123456789", "C'1")], salesforce)

        assert any("'C\\'1'" in soql for soql in salesforce.soqls)


def test_api_names_are_written_only_in_salesforce_module() -> None:
    """API 名を直すのは src/salesforce.py の定数だけでよい（ほかのファイルに書いていない）。"""
    src = Path(run_module.__file__).parent
    names = set(
        re.findall(r'"(\w+__c|OwnerId)"', (src / "salesforce.py").read_text(encoding="utf-8"))
    )
    assert names
    for path in src.glob("*.py"):
        if path.name != "salesforce.py":
            text = path.read_text(encoding="utf-8")
            assert not [name for name in names if name in text], path.name
