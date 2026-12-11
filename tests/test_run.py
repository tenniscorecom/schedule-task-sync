"""src/run.py の突き合わせとタスク作成。

Access と Salesforce は偽物に差し替える。偽の Salesforce は受け取った SOQL の
IN / LIKE の値で絞って返すので、SOQL の組み立て（分割・引用符）も一緒に確かめられる。
"""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from comken import Config, dry_run
from comken.core.table import Table
from comken.exceptions import ComkenError, SalesforceInsertError
from comken.runtime import is_dry_run

import src.run as run_module
from src.run import (
    CONTACT_CUSTOMER_CODE,
    SCHEDULE_SUBJECT,
    TASK_CONTACT,
    TASK_CUSTOMER_CODE,
    TASK_KEY,
    TASK_OBJECT,
    TASK_SUBJECT,
    Judgement,
    Status,
    read_receipts,
    run,
)

SUBJECT = SCHEDULE_SUBJECT


class FakeSalesforce:
    """``query_rows`` と ``insert_many`` だけを持つ偽の Salesforce。

    API 名は src/run.py の定数から読むので、定数を実名に直してもテストはそのまま通る。
    """

    def __init__(self, *, tasks: list[dict[str, str]], contacts: list[dict[str, str]]) -> None:
        # tasks: {"Id", "Subject", "Key", "Contact", "CustomerCode"}（_task() で作る）
        # contacts: {"Id", "CustomerCode"}
        self.tasks = tasks
        self.contacts = contacts
        self.soqls: list[str] = []
        self.inserted: list[tuple[str, dict[str, Any]]] = []
        # このコンタクトに紐付けるタスクは Salesforce に断られる
        self.rejected_contacts: set[str] = set()

    def __enter__(self) -> "FakeSalesforce":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def query_rows(self, soql: str) -> Iterator[dict[str, Any]]:
        self.soqls.append(soql)
        in_list = re.search(r"IN \((.*)\)", soql)
        values = set(re.findall(r"'([^']*)'", in_list.group(1))) if in_list else set()
        select = soql.split("FROM")[0]
        if "FROM Contact\n" in soql:
            for contact in self.contacts:
                if contact["CustomerCode"] in values:
                    yield {"Id": contact["Id"], CONTACT_CUSTOMER_CODE: contact["CustomerCode"]}
            return
        assert f"FROM {TASK_OBJECT}\n" in soql
        # 件名の条件が SOQL に無ければ絞らない（条件の書き忘れをテストで見つけるため）
        is_subject_filtered = f"{TASK_SUBJECT} LIKE '%{SUBJECT}%'" in soql
        prefixes = re.findall(rf"{TASK_KEY} LIKE '(\d+)%'", soql)
        for task in self.tasks:
            if is_subject_filtered and SUBJECT not in task["Subject"]:
                continue
            by_key = any(task["Key"].startswith(prefix) for prefix in prefixes)
            if not by_key and task["CustomerCode"] not in values:
                continue
            row = {"Id": task["Id"]}
            # SELECT に書いていない項目は返らない（書き忘れをテストで見つけるため）
            for field, value in (
                (TASK_KEY, task["Key"]),
                (TASK_SUBJECT, task["Subject"]),
                (TASK_CONTACT, task["Contact"]),
                (TASK_CUSTOMER_CODE, task["CustomerCode"]),
            ):
                if field in select:
                    row[field] = value
            yield row

    def insert_many(self, object_name: str, records: list[dict[str, Any]]) -> list[str]:
        """本物と同じく、作れない行があっても残りを作り、最後に例外で知らせる。"""
        # dry-run 中に呼ばれたら、作らずに確かめるという約束が破れている
        assert not is_dry_run()
        record_ids: list[str] = []
        failures: list[tuple[int, str]] = []
        for index, data in enumerate(records):
            if data.get(TASK_CONTACT) in self.rejected_contacts:
                record_ids.append("")
                failures.append((index, "FIELD_INTEGRITY_EXCEPTION: 作れません"))
                continue
            self.inserted.append((object_name, data))
            record_ids.append(f"NEW{len(self.inserted)}")
        if failures:
            raise SalesforceInsertError(object_name, record_ids, failures)
        return record_ids


class RecordingSalesforce:
    """送られた SOQL と作るレコードを覚えるだけの偽の Salesforce（API 名を変えたテスト用）。

    タスクは無く、どのお客様ID にもコンタクトが 1 件ある。
    """

    def __init__(self) -> None:
        self.soqls: list[str] = []
        self.inserted: list[tuple[str, list[dict[str, Any]]]] = []

    def __enter__(self) -> "RecordingSalesforce":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def query_rows(self, soql: str) -> Iterator[dict[str, Any]]:
        self.soqls.append(soql)
        if "FROM Contact\n" in soql:
            yield {"Id": "CON1", run_module.CONTACT_CUSTOMER_CODE: "C1"}

    def insert_many(self, object_name: str, records: list[dict[str, Any]]) -> list[str]:
        self.inserted.append((object_name, records))
        return ["NEW1"] * len(records)


class FakeAccess:
    """``read_table`` で決まった表を返す偽の AccessDatabase。"""

    table = Table([], [])

    def __init__(self, path: Path) -> None:
        self.path = path

    def __enter__(self) -> "FakeAccess":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read_table(self, source: str) -> Table:
        return self.table


def _task(
    task_id: str, key: str, customer: str, subject: str = SUBJECT, contact: str = "CON9"
) -> dict[str, str]:
    # contact を空にすると、コンタクトが紐付いていないタスク（customer も無視される）
    return {
        "Id": task_id,
        "Subject": subject,
        "Key": key,
        "Contact": contact,
        "CustomerCode": customer if contact else "",
    }


@pytest.fixture
def setup(tmp_path, monkeypatch):
    """config・Access・Salesforce を差し替え、run() を呼んで判定を返す関数を渡す。"""
    config_path = tmp_path / "config.ini"
    config_path.write_text(f"[FILES]\nACCESS_PATH = {tmp_path / 'a.accdb'}\n", encoding="utf-8")
    monkeypatch.setattr(run_module, "config", Config(config_path))
    monkeypatch.setattr(run_module, "AccessDatabase", FakeAccess)

    def _run(receipts: list[tuple[object, object]], salesforce: FakeSalesforce) -> list[Judgement]:
        FakeAccess.table = Table(
            ["受付番号", "お客様ID"],
            [{"受付番号": number, "お客様ID": customer} for number, customer in receipts],
        )
        monkeypatch.setattr(run_module, "SALESFORCE_SITE", lambda **_: salesforce)
        return run()

    return _run


def _row(result: list[Judgement], receipt_no: str) -> Judgement:
    return next(row for row in result if row.receipt_no == receipt_no)


def _status(result: list[Judgement], receipt_no: str) -> str:
    return _row(result, receipt_no).status


class TestMatchByLinkKey:
    def test_first_10_digits_of_link_key_match_receipt(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[_task("T1", "0123456789-01", "C9")], contacts=[])
        result = setup([("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.MATCHED_BY_KEY
        assert salesforce.inserted == []

    def test_task_with_other_subject_does_not_count(self, setup) -> None:
        salesforce = FakeSalesforce(
            tasks=[_task("T1", "0123456789-01", "C1", subject="訪問")],
            contacts=[{"Id": "CON1", "CustomerCode": "C1"}],
        )
        result = setup([("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.CREATED

    def test_tasks_are_fetched_without_subject_filter(self, setup) -> None:
        """件名は SOQL で絞らない（電話コンサルなどもあとで使うため）。判定は日程調整依頼だけ。"""
        salesforce = FakeSalesforce(
            tasks=[_task("T1", "0123456789-01", "C1", subject="電話コンサル")],
            contacts=[{"Id": "CON1", "CustomerCode": "C1"}],
        )
        result = setup([("0123456789", "C1")], salesforce)

        task_soqls = [soql for soql in salesforce.soqls if f"FROM {TASK_OBJECT}" in soql]
        assert task_soqls
        assert all(f"{TASK_SUBJECT} LIKE" not in soql for soql in task_soqls)
        assert _status(result, "0123456789") == Status.CREATED

    def test_link_key_task_without_contact_is_warned_and_not_created(self, setup, caplog) -> None:
        salesforce = FakeSalesforce(
            tasks=[_task("T1", "0123456789-01", "C1", contact="")],
            contacts=[{"Id": "CON1", "CustomerCode": "C1"}],
        )
        result = setup([("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.KEY_WITHOUT_CONTACT
        assert salesforce.inserted == []
        warnings = [
            record.getMessage() for record in caplog.records if record.levelname == "WARNING"
        ]
        assert any(
            Status.KEY_WITHOUT_CONTACT in message and "0123456789" in message
            for message in warnings
        )

    def test_one_linked_task_is_enough(self, setup) -> None:
        """同じ連携キーのタスクが複数あり、1 つでもコンタクトが付いていれば作成済み。"""
        salesforce = FakeSalesforce(
            tasks=[
                _task("T1", "0123456789-01", "C1"),
                _task("T2", "0123456789-02", "C1", contact=""),
            ],
            contacts=[],
        )
        result = setup([("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.MATCHED_BY_KEY


class TestMatchByCustomerID:
    def test_receipt_matched_by_link_key_keeps_that_status(self, setup) -> None:
        """同じお客様の別の受付がお客様ID で一致しても、連携キーで一致した受付はそのまま。"""
        salesforce = FakeSalesforce(
            tasks=[_task("T1", "0123456789-01", "C1"), _task("T2", "", "C1")], contacts=[]
        )
        result = setup([("0123456789", "C1"), ("0123456780", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.MATCHED_BY_KEY
        assert _status(result, "0123456780") == Status.MATCHED_BY_CUSTOMER

    @pytest.mark.parametrize("key", ["", "999999999999", "9999999999", "01"])
    def test_task_with_unusable_link_key_matches_by_customer_id(self, setup, key) -> None:
        salesforce = FakeSalesforce(tasks=[_task("T1", key, "C1")], contacts=[])
        result = setup([("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.MATCHED_BY_CUSTOMER
        assert salesforce.inserted == []

    def test_task_linked_to_another_receipt_does_not_count(self, setup) -> None:
        """同じお客様でも、連携キーが正しく入ったタスクは別の受付のもの。"""
        salesforce = FakeSalesforce(
            tasks=[_task("T1", "1111111111-01", "C1")],
            contacts=[{"Id": "CON1", "CustomerCode": "C1"}],
        )
        result = setup([("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.CREATED


class TestCreateTask:
    def test_creates_task_linked_to_contact_of_customer_id(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[{"Id": "CON1", "CustomerCode": "C1"}])
        result = setup([("0123456789", "C1")], salesforce)

        assert salesforce.inserted == [(TASK_OBJECT, {TASK_SUBJECT: SUBJECT, TASK_CONTACT: "CON1"})]
        row = result[0]
        assert row.status == Status.CREATED
        assert row.contact_id == "CON1"
        assert row.task_id == "NEW1"

    def test_two_receipts_of_same_customer_get_one_task_each(self, setup) -> None:
        """同じお客様でも、タスクは受付ごとに作る（ユーザーの判断）。"""
        salesforce = FakeSalesforce(tasks=[], contacts=[{"Id": "CON1", "CustomerCode": "C1"}])
        result = setup([("0123456789", "C1"), ("0123456780", "C1")], salesforce)

        assert [row.status for row in result] == [Status.CREATED, Status.CREATED]
        assert len(salesforce.inserted) == 2

    def test_no_contact_is_not_created(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[])
        result = setup([("0123456789", "C1"), ("0123456780", "")], salesforce)

        assert _status(result, "0123456789") == Status.NO_CONTACT
        assert _status(result, "0123456780") == Status.NO_CONTACT
        assert salesforce.inserted == []

    def test_many_contacts_are_not_created(self, setup) -> None:
        salesforce = FakeSalesforce(
            tasks=[],
            contacts=[
                {"Id": "CON1", "CustomerCode": "C1"},
                {"Id": "CON2", "CustomerCode": "C1"},
            ],
        )
        result = setup([("0123456789", "C1")], salesforce)

        assert _status(result, "0123456789") == Status.MANY_CONTACTS
        assert salesforce.inserted == []

    def test_rejected_task_is_reported_and_others_are_created(self, setup) -> None:
        salesforce = FakeSalesforce(
            tasks=[],
            contacts=[
                {"Id": "CON1", "CustomerCode": "C1"},
                {"Id": "CON2", "CustomerCode": "C2"},
            ],
        )
        salesforce.rejected_contacts = {"CON1"}
        result = setup([("0123456789", "C1"), ("0123456780", "C2")], salesforce)

        rejected = _row(result, "0123456789")
        assert rejected.status == Status.FAILED
        assert "FIELD_INTEGRITY_EXCEPTION" in rejected.error
        assert rejected.task_id == ""
        created = _row(result, "0123456780")
        assert created.status == Status.CREATED
        assert created.task_id == "NEW1"

    def test_dry_run_keeps_status_to_create(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[{"Id": "CON1", "CustomerCode": "C1"}])
        with dry_run():
            result = setup([("0123456789", "C1")], salesforce)

        assert result[0].status == Status.TO_CREATE
        assert result[0].task_id == ""

    def test_duplicate_access_rows_create_one_task(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[{"Id": "CON1", "CustomerCode": "C1"}])
        result = setup([("0123456789", "C1"), ("0123456789", "C1")], salesforce)

        assert len(result) == 1
        assert len(salesforce.inserted) == 1


class TestQueries:
    def test_queries_are_split_into_chunks(self, setup, monkeypatch) -> None:
        monkeypatch.setattr(run_module, "CHUNK_SIZE", 2)
        salesforce = FakeSalesforce(tasks=[], contacts=[])
        receipts = [(f"000000000{index}", f"C{index}") for index in range(5)]
        setup(receipts, salesforce)

        tasks_soqls = [soql for soql in salesforce.soqls if f"FROM {TASK_OBJECT}" in soql]
        assert len(tasks_soqls) == 3

    def test_api_names_come_only_from_constants(self, setup, monkeypatch) -> None:
        """API 名の定数を変えると、SOQL と作るレコードの両方がその名前になる。"""
        renamed = {
            "TASK_OBJECT": "Renamed1__c",
            "TASK_SUBJECT": "Renamed2__c",
            "TASK_KEY": "Renamed3__c",
            "TASK_CONTACT": "Renamed4__c",
            "CONTACT_CUSTOMER_CODE": "Renamed6__c",
            # 本物は TASK_CONTACT から組み立てる（モジュールを読み込んだときに決まる）
            "TASK_CUSTOMER_CODE": "Renamed4__r.Renamed6__c",
        }
        for name, value in renamed.items():
            monkeypatch.setattr(run_module, name, value)
        salesforce = RecordingSalesforce()
        setup([("0123456789", "C1")], salesforce)

        sent = "\n".join([*salesforce.soqls, repr(salesforce.inserted)])
        for original in (TASK_OBJECT, TASK_SUBJECT, TASK_KEY, TASK_CONTACT, TASK_CUSTOMER_CODE):
            assert original not in sent
        for value in renamed.values():
            assert value in sent

    def test_receipt_numbers_keep_leading_zeros(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[_task("T1", "0012345678-01", "C9")], contacts=[])
        result = setup([("0012345678", "C1")], salesforce)

        assert _status(result, "0012345678") == Status.MATCHED_BY_KEY

    def test_quote_in_customer_id_is_escaped(self, setup) -> None:
        salesforce = FakeSalesforce(tasks=[], contacts=[])
        setup([("0123456789", "C'1")], salesforce)

        assert any("'C\\'1'" in soql for soql in salesforce.soqls)


class TestReadReceipts:
    def test_missing_column_names_the_query(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(run_module, "AccessDatabase", FakeAccess)
        FakeAccess.table = Table(["受付番号"], [{"受付番号": "0123456789"}])

        with pytest.raises(ComkenError, match="お客様ID"):
            read_receipts(tmp_path / "a.accdb")

    def test_empty_query_has_no_receipts(self, tmp_path, monkeypatch) -> None:
        """0 件のときは Access から列名が取れないので、列が無いエラーにしない。"""
        monkeypatch.setattr(run_module, "AccessDatabase", FakeAccess)
        FakeAccess.table = Table([], [])

        assert read_receipts(tmp_path / "a.accdb") == []
