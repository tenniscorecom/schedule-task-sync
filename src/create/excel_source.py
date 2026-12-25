"""本番の API がまだ使えない間、タスク2・コンタクトを Excel の表から読む。

Salesforce から書き出したタスク2・コンタクトを、1 つのブックの 2 つのテーブルに貼っておく。
見出しは API 名（Data Loader で書き出したときの名前）。API から読むときと同じ判定になるよう、
連携キー・お客様ID でしぼる条件も SOQL と同じにする。

config.ini の ``[SALESFORCE] READ_FROM_EXCEL = true`` のときに使う。
"""

import datetime as dt
from collections.abc import Iterable
from pathlib import Path

from comken.core.text import normalize
from comken.toolbox.excel import Excel

from src.create.access import OLD_KEY
from src.create.find_tasks import CONTACT_FIELDS, TASK_FIELDS, Task
from src.result import cell_date, read_table
from src.salesforce import Contact, Task2

# テーブルに要る見出しは、SOQL の SELECT と同じ一覧（src/create/find_tasks.py）。
# タスクは、API なら WHERE で絞る作成日時も、Excel では読んで絞るので足す
TASK_COLUMNS = [*TASK_FIELDS, Task2.CREATED_DATE]
# 突き合わせに使う列。数値のセルだと先頭の 0 が消え、タスクを見つけられずに二重に作る
TEXT_COLUMNS = [Task2.LINK_KEY, Task2.CUSTOMER_CODE]


class ExcelSource:
    """Excel から読んだタスク2・コンタクト。最初に全部を読み、あとは引くだけ。"""

    def __init__(self, path: Path, created_since: dt.date) -> None:
        """``created_since`` より前に作られたタスクは読まない（API の LAST_N_DAYS と同じ）。"""
        with Excel(path, read_only=True) as excel:
            task_rows = read_table(excel, Task2.TABLE, TASK_COLUMNS, TEXT_COLUMNS)
            contact_rows = read_table(excel, Contact.TABLE, CONTACT_FIELDS, TEXT_COLUMNS)
        tasks = [
            Task(
                task_id=str(row["Id"]),
                key=str(row[Task2.LINK_KEY]).strip(),
                subject=normalize(row[Task2.SUBJECT]),
                status=normalize(row[Task2.STATUS]),
                has_contact=bool(row[Task2.CONTACT]),
                customer_id=normalize(row[Task2.CUSTOMER_CODE]),
                fields={name: normalize(row[name]) for name in TASK_FIELDS},
            )
            for number, row in enumerate(task_rows, start=2)
            if cell_date(row[Task2.CREATED_DATE], Task2.TABLE, Task2.CREATED_DATE, number)
            >= created_since
        ]
        # 毎回全部をなめると遅いので、連携キーと、旧連携キーのタスクのお客様ID で引けるようにする
        self._by_key: dict[str, list[Task]] = {}
        self._old_by_customer: dict[str, list[Task]] = {}
        for task in tasks:
            self._by_key.setdefault(task.key, []).append(task)
            if task.key == OLD_KEY and task.customer_id:
                self._old_by_customer.setdefault(task.customer_id, []).append(task)
        # お客様ID → コンタクトの Id の一覧（API から読むときと同じ形）
        self._contacts: dict[str, list[str]] = {}
        for row in contact_rows:
            code = normalize(row[Contact.CUSTOMER_CODE])
            self._contacts.setdefault(code, []).append(str(row["Id"]))

    def find_tasks(self, link_keys: Iterable[str], customer_ids: list[str]) -> list[Task]:
        """連携キーが同じタスクと、旧連携キーでカスタマーコードがお客様ID のタスク。

        しぼり方は src/create/find_tasks.py の find_tasks と同じ。
        """
        found: dict[str, Task] = {}
        for key in link_keys:
            for task in self._by_key.get(key, []):
                found[task.task_id] = task
        for customer_id in customer_ids:
            for task in self._old_by_customer.get(customer_id, []):
                found[task.task_id] = task
        return list(found.values())

    def find_contacts(self, customer_ids: list[str]) -> dict[str, list[str]]:
        """お客様ID（空でないもの）ごとの、コンタクトの Id。"""
        return {
            customer_id: self._contacts[customer_id]
            for customer_id in customer_ids
            if customer_id in self._contacts
        }
