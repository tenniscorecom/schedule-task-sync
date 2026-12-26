"""テスト用の偽の Access と Salesforce と config。

偽の Salesforce は受け取った SOQL の IN / LIKE の値で絞って返すので、SOQL の組み立て
（分割・引用符）も一緒に確かめられる。API 名は src/salesforce.py から読む。
"""

import datetime as dt
import re
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, ClassVar

import win32file
from comken.core.config import Config
from comken.core.dates import today
from comken.core.table import Table
from comken.exceptions import (
    SalesforceError,
    SalesforceInsertError,
    SalesforceInsertStoppedError,
    SalesforceRequestError,
)
from comken.runtime import is_dry_run

from src.salesforce import Contact, Task2

# テスト用の config.ini に書く、案件のクエリ名
JOB_QUERY = "Q_タスク作成"

# config.ini.example と同じ件名の言葉（write_config で書く値）
SUBJECT = "日程調整依頼"


def to_table(rows: Iterable[dict[str, Any]]) -> Table:
    """本物の query と同じ形の Table（列は全部の行のキーを合わせたもの。無い値は空文字）。"""
    rows = list(rows)
    columns = list(dict.fromkeys(name for row in rows for name in row))
    return Table(columns, [{name: row.get(name, "") for name in columns} for row in rows])


class FakeSalesforce:
    """``query`` と ``insert_many`` だけを持つ偽の Salesforce。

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
        self.sent: list[list[str]] = []  # 送った回ごとの連携キー
        # 1 回に送る件数（本物は comken の INSERT_BATCH_SIZE = 200）
        self.batch_size = 200

    def __enter__(self) -> "FakeSalesforce":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def query(self, soql: str) -> Table:
        return to_table(self._rows(soql))

    def _rows(self, soql: str) -> Iterator[dict[str, Any]]:
        self.soqls.append(soql)
        select = soql.split("FROM")[0]
        if f"FROM {Contact.OBJECT}\n" in soql:
            values = _in_values(soql, Contact.CUSTOMER_CODE)
            if values & self.broken_customer_ids:
                raise SalesforceError("Salesforce に接続できませんでした")
            for contact in self.contacts:
                if contact["CustomerCode"] in values:
                    yield {"Id": contact["Id"], Contact.CUSTOMER_CODE: contact["CustomerCode"]}
            return
        assert f"FROM {Task2.OBJECT}\n" in soql
        keys = _in_values(soql, Task2.LINK_KEY)
        customers = _in_values(soql, Task2.CUSTOMER_CODE)
        # お客様ID の条件に、連携キーの条件（= '値' / = null）も付いていれば、それも当てはめる
        key_equals = set(re.findall(rf"{Task2.LINK_KEY} = '([^']*)'", soql))
        if f"{Task2.LINK_KEY} = null" in soql:
            key_equals.add("")
        for task in _recent_tasks(self.tasks, soql):
            by_customer = task["CustomerCode"] in customers and (
                not key_equals or task["Key"] in key_equals
            )
            if task["Key"] not in keys and not by_customer:
                continue
            row = {"Id": task["Id"]}
            # SELECT に書いていない項目は返らない（書き忘れをテストで見つけるため）
            for field, value in (
                (Task2.LINK_KEY, task["Key"]),
                (Task2.SUBJECT, task["Subject"]),
                (Task2.STATUS, task["Status"]),
                (Task2.CONTACT, task["Contact"]),
                (Task2.CUSTOMER_CODE, task["CustomerCode"]),
                *((name, value) for name, value in task.items() if name.endswith("__c")),
            ):
                if field in select:
                    row[field] = value
            yield row

    def insert_many(self, object_name: str, records: list[dict[str, Any]]) -> list[str]:
        """本物と同じく batch_size 件ずつ送る。作れない行があっても残りを作り、最後に知らせる。

        ある回が断られた・繋がらなかったら、本物と同じくそこで止まり、前の回の結果を例外に載せる。
        """
        # dry-run 中に呼ばれたら、作らずに確かめるという約束が破れている
        assert not is_dry_run()
        record_ids: list[str] = []
        failures: list[tuple[int, str]] = []
        for start in range(0, len(records), self.batch_size):
            batch = records[start : start + self.batch_size]
            self.sent.append([data[Task2.LINK_KEY] for data in batch])
            contact_ids = {data.get(Task2.CONTACT) for data in batch}
            stop: SalesforceError | None = None
            if contact_ids & self.disconnected_contacts:
                stop = SalesforceError("Salesforce に接続できませんでした")
            elif contact_ids & self.refused_contacts:
                stop = SalesforceRequestError(
                    "POST", "/composite/sobjects", 400, "INVALID_FIELD: 項目"
                )
            if stop:
                raise SalesforceInsertStoppedError(
                    object_name,
                    record_ids,
                    failures,
                    start + len(batch),
                    len(records),
                    maybe_created=not isinstance(stop, SalesforceRequestError),
                    cause=stop,
                ) from stop
            for offset, data in enumerate(batch):
                if data.get(Task2.CONTACT) in self.rejected_contacts:
                    record_ids.append("")
                    failures.append((start + offset, "FIELD_INTEGRITY_EXCEPTION: 作れません"))
                    continue
                self.inserted.append((object_name, data))
                record_ids.append(f"NEW{len(self.inserted)}")
        if failures:
            raise SalesforceInsertError(object_name, record_ids, failures)
        return record_ids


def _in_values(soql: str, field: str) -> set[str]:
    """SOQL の「field IN (...)」に並んだ値。無ければ空。"""
    found = re.search(rf"{field} IN \(([^)]*)\)", soql)
    return set(re.findall(r"'([^']*)'", found.group(1))) if found else set()


def _recent_tasks(tasks: list[dict[str, str]], soql: str) -> list[dict[str, str]]:
    """SOQL の作成日の条件（LAST_N_DAYS）に入るタスク。条件が無ければ止める（書き忘れ検出）。"""
    days = re.search(rf"{Task2.CREATED_DATE} = LAST_N_DAYS:(\d+) AND ", soql)
    assert days, "SOQL に作成日の条件がありません"
    since = today() - dt.timedelta(days=int(days.group(1)))
    return [task for task in tasks if dt.date.fromisoformat(task["Created"][:10]) >= since]


def task(
    task_id: str,
    key: str,
    customer: str,
    subject: str = SUBJECT,
    contact: str = "CON9",
    status: str = "",
    created: str = "",
    fields: dict[str, str] | None = None,
) -> dict[str, str]:
    """偽の Salesforce に置くタスク。contact を空にすると、コンタクトが紐付いていないタスク。

    created（作成日時）を省くと今日に作ったタスク。
    fields は、作らない条件の表に書いた項目（API 名 → 値）。
    """
    return {
        "Id": task_id,
        "Subject": subject,
        "Key": key,
        "Contact": contact,
        "CustomerCode": customer,  # タスク自身のカスタマーコード
        "Status": status,
        "Created": created or today().isoformat() + "T00:00:00.000Z",
    } | (fields or {})


def write_config(
    folder: Path,
    *,
    name: str = "config.ini",
    sandbox: str = "true",
    job_query: str = JOB_QUERY,
    created_days: str = "30",
    body: str = "アポを{日付}以降でお願いします。",
    new_subject: str = "{日程調整}（{工事}）",
) -> Config:
    """テスト用の config.ini を書いて、読み込んだ Config を返す。

    Config は同じパスのファイルを読み直さないので、1 つのテストで 2 つ以上書くときは
    name を変える。
    """
    path = folder / name
    path.write_text(
        "[SALESFORCE]\n"
        f"SANDBOX = {sandbox}\n"
        f"TASK_CREATED_DAYS = {created_days}\n"
        "\n"
        "[ACCESS]\n"
        "DATABASE_PATH = ./受付.accdb\n"
        f"JOB_QUERY = {job_query}\n"
        "\n"
        "[RESULT]\n"
        "OUTPUT_FOLDER = ./out\n"
        "\n"
        "[SUBJECT]\n"
        f"SCHEDULE = {SUBJECT}\n"
        "LINE = 回線\n"
        "TV = 光テレビ\n"
        f"NEW = {new_subject}\n"
        "\n"
        "[NEW_TASK]\n"
        f"BODY = {body}\n"
        "RECORD_TYPE_ID = RT1\n"
        "LINE_WORK_CONTENTS_ID = 作業内容1\n"
        "TV_WORK_CONTENTS_ID = 作業内容2\n",
        encoding="utf-8",
    )
    return Config(path)


class FakeAccess:
    """``read_table`` で、名前ごとに決まった表を返す偽の AccessDatabase。"""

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
        cls.tables = {JOB_QUERY: jobs}


@contextmanager
def opened_in_excel(path: Path) -> Iterator[None]:
    """Excel で開いているときと同じく、ほかからの書き込みと削除を拒む形でファイルを開いておく。"""
    handle = win32file.CreateFile(
        str(path),
        win32file.GENERIC_READ,
        win32file.FILE_SHARE_READ,  # 読むのは許し、書き込み・削除は許さない
        None,
        win32file.OPEN_EXISTING,
        0,
        None,
    )
    try:
        yield
    finally:
        handle.Close()
