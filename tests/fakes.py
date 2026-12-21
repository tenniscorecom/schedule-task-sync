"""テスト用の偽の Access と Salesforce と config。

偽の Salesforce は受け取った SOQL の IN / LIKE の値で絞って返すので、SOQL の組み立て
（分割・引用符）も一緒に確かめられる。API 名は src/salesforce.py から読む。
"""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, ClassVar

from comken.core.config import Config
from comken.core.table import Table
from comken.exceptions import SalesforceError, SalesforceInsertError, SalesforceRequestError
from comken.runtime import is_dry_run

from src.access import (
    ENABLED_MASTER,
    LEAD_DAYS_MASTER,
    OWNER_MASTER,
    TEAM_MASTER,
    WORK_COMPANY_MASTER,
    Master,
)
from src.salesforce import (
    CONTACT_CUSTOMER_CODE,
    TASK_CONTACT,
    TASK_CUSTOMER_CODE,
    TASK_KEY,
    TASK_OBJECT,
    TASK_STATUS,
    TASK_SUBJECT,
)

# テスト用の config.ini に書く、案件のクエリ名
RECEIPT_QUERY = "Q_受付"

# config.ini.example と同じ件名の言葉（write_config で書く値）
SUBJECT = "日程調整依頼"


class FakeSalesforce:
    """``query_rows`` と ``insert_many`` だけを持つ偽の Salesforce。

    API 名は src/salesforce.py から読むので、定数を実名に直してもテストはそのまま通る。
    """

    def __init__(self, *, tasks: list[dict[str, str]], contacts: list[dict[str, str]]) -> None:
        # tasks: {"Id", "Subject", "Key", "Contact", "CustomerCode", "Status"}（task() で作る）
        # contacts: {"Id", "CustomerCode"}
        self.tasks = tasks
        self.contacts = contacts
        self.soqls: list[str] = []
        self.inserted: list[tuple[str, dict[str, Any]]] = []
        # このコンタクトに紐付けるタスクは Salesforce に断られる
        self.rejected_contacts: set[str] = set()
        # このコンタクトに紐付けるタスクを送ると、通信が切れる
        self.disconnected_contacts: set[str] = set()
        # このコンタクトに紐付けるタスクを送ると、要求ごと断られる（400）
        self.refused_contacts: set[str] = set()
        # このお客様ID のコンタクトを探すと、通信が切れる
        self.broken_customer_ids: set[str] = set()
        # insert_many に送ったタスクの連携キー（送るたびに 1 つの一覧）。送り直しを見つけるため
        self.sent: list[list[str]] = []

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
            if values & self.broken_customer_ids:
                raise SalesforceError("Salesforce に接続できませんでした")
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
                (TASK_STATUS, task["Status"]),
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
        self.sent.append([data[TASK_KEY] for data in records])
        contact_ids = {data.get(TASK_CONTACT) for data in records}
        if contact_ids & self.disconnected_contacts:
            raise SalesforceError("Salesforce に接続できませんでした")
        if contact_ids & self.refused_contacts:
            raise SalesforceRequestError("POST", "/composite/sobjects", 400, "INVALID_FIELD: 項目")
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


def task(
    task_id: str,
    key: str,
    customer: str,
    subject: str = SUBJECT,
    contact: str = "CON9",
    status: str = "",
) -> dict[str, str]:
    """偽の Salesforce に置くタスク。contact を空にすると、コンタクトが紐付いていないタスク。"""
    return {
        "Id": task_id,
        "Subject": subject,
        "Key": key,
        "Contact": contact,
        "CustomerCode": customer if contact else "",
        "Status": status,
    }


def _master(master: Master, pairs: dict[str, object]) -> Table:
    return Table(
        [master.key, master.value], [{master.key: k, master.value: v} for k, v in pairs.items()]
    )


def contractor_master(contractors: dict[str, tuple[object, object]]) -> Table:
    """工事委託会社のマスタ。会社ごとに（日数, 有効）。"""
    return Table(
        [LEAD_DAYS_MASTER.key, LEAD_DAYS_MASTER.value, ENABLED_MASTER.value],
        [
            {
                LEAD_DAYS_MASTER.key: name,
                LEAD_DAYS_MASTER.value: days,
                ENABLED_MASTER.value: enabled,
            }
            for name, (days, enabled) in contractors.items()
        ],
    )


def write_config(
    folder: Path,
    *,
    name: str = "config.ini",
    dry_run: str = "true",
    sandbox: str = "true",
    receipt_query: str = RECEIPT_QUERY,
    new_subject: str = "{日程調整}（{工事}）",
) -> Config:
    """テスト用の config.ini を書いて、読み込んだ Config を返す。

    Config は同じパスのファイルを読み直さないので、1 つのテストで 2 つ以上書くときは
    name を変える。
    """
    path = folder / name
    path.write_text(
        "[RUN]\n"
        f"DRY_RUN = {dry_run}\n"
        "\n"
        "[SALESFORCE]\n"
        f"SANDBOX = {sandbox}\n"
        "\n"
        "[ACCESS]\n"
        "DATABASE_PATH = ./受付.accdb\n"
        f"RECEIPT_QUERY = {receipt_query}\n"
        "\n"
        "[RESULT]\n"
        "OUTPUT_FOLDER = ./out\n"
        "\n"
        "[SUBJECT]\n"
        f"SCHEDULE = {SUBJECT}\n"
        "LINE = 回線\n"
        "TV = 光テレビ\n"
        "CONSULT = 電話コンサル\n"
        f"NEW = {new_subject}\n",
        encoding="utf-8",
    )
    return Config(path)


class FakeAccess:
    """``read_table`` で、名前ごとに決まった表を返す偽の AccessDatabase。

    マスタは、どの案件でもタスクを作れる中身を最初から入れておく（テストで差し替える）。
    """

    tables: ClassVar[dict[str, Table]] = {}

    def __init__(self, path: Path) -> None:
        self.path = path

    def __enter__(self) -> "FakeAccess":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def read_table(self, source: str) -> Table:
        return self.tables[source]

    @classmethod
    def reset(cls, jobs: Table) -> None:
        cls.tables = {
            RECEIPT_QUERY: jobs,
            LEAD_DAYS_MASTER.table: contractor_master({"委託A": (15, True)}),
            WORK_COMPANY_MASTER.table: _master(WORK_COMPANY_MASTER, {"作業A": "WC1"}),
            OWNER_MASTER.table: _master(OWNER_MASTER, {"班1": "USER1"}),
            TEAM_MASTER.table: _master(TEAM_MASTER, {"局1": "班1"}),
        }

    @classmethod
    def set_master(cls, master: Master, pairs: dict[str, object]) -> None:
        cls.tables[master.table] = _master(master, pairs)
