"""本番の API がまだ使えない間、タスク2・コンタクトを Excel の表から読む。

Salesforce から書き出したタスク2・コンタクトを、1 つのブックの 2 つのテーブルに貼っておく。
見出しは API 名（Data Loader で書き出したときの名前）。API から読むときと同じ判定になるよう、
受付番号・お客様ID でしぼる条件も SOQL と同じにする。

config.ini の ``[SALESFORCE] READ_FROM_EXCEL = true`` のときに使う。
"""

import datetime as dt
from collections.abc import Iterable
from pathlib import Path

from comken.core.text import normalize
from comken.exceptions import ComkenError
from comken.toolbox.excel import Excel

from src.salesforce import (
    CONTACT_CUSTOMER_CODE,
    TASK_CONTACT,
    TASK_CREATED,
    TASK_CUSTOMER_CODE,
    TASK_KEY,
    TASK_STATUS,
    TASK_SUBJECT,
    Task,
)

# ブックの中のテーブル名（Excel の「テーブル デザイン」で付ける名前）
TASK_TABLE = "タスク"
CONTACT_TABLE = "コンタクト"
# テーブルに要る見出し。タスクのコンタクトのカスタマーコードは、SOQL と同じ
# 「参照項目の __r. カスタマーコード」の見出しにする（TASK_CUSTOMER_CODE）
TASK_COLUMNS = [
    "Id",
    TASK_KEY,
    TASK_SUBJECT,
    TASK_STATUS,
    TASK_CONTACT,
    TASK_CUSTOMER_CODE,
    TASK_CREATED,
]
CONTACT_COLUMNS = ["Id", CONTACT_CUSTOMER_CODE]


class ExcelSource:
    """Excel から読んだタスク2・コンタクト。最初に全部を読み、あとは引くだけ。"""

    def __init__(self, path: Path, created_since: dt.date) -> None:
        """``created_since`` より前に作られたタスクは読まない（API の LAST_N_DAYS と同じ）。"""
        with Excel(path, read_only=True) as excel:
            task_rows = _read(excel, TASK_TABLE, TASK_COLUMNS)
            contact_rows = _read(excel, CONTACT_TABLE, CONTACT_COLUMNS)
        tasks = [
            Task(
                task_id=str(row["Id"]),
                key=str(row[TASK_KEY]).strip(),
                subject=normalize(row[TASK_SUBJECT]),
                status=normalize(row[TASK_STATUS]),
                has_contact=bool(row[TASK_CONTACT]),
                customer_id=normalize(row[TASK_CUSTOMER_CODE]),
            )
            for number, row in enumerate(task_rows, start=2)
            if _created_date(row[TASK_CREATED], number) >= created_since
        ]
        # 毎回全部をなめると遅いので、受付番号（連携キーの先頭 10 桁）とお客様ID で引けるようにする
        self._by_receipt: dict[str, list[Task]] = {}
        self._by_customer: dict[str, list[Task]] = {}
        for task in tasks:
            self._by_receipt.setdefault(task.key[:10], []).append(task)
            if task.customer_id:
                self._by_customer.setdefault(task.customer_id, []).append(task)
        # お客様ID → コンタクトの Id の一覧（API から読むときと同じ形）
        self._contacts: dict[str, list[str]] = {}
        for row in contact_rows:
            code = normalize(row[CONTACT_CUSTOMER_CODE])
            self._contacts.setdefault(code, []).append(str(row["Id"]))

    def find_tasks(self, receipt_nos: Iterable[str], customer_ids: list[str]) -> list[Task]:
        """連携キーが受付番号で始まるか、コンタクトがお客様ID のタスク。

        しぼり方は src/salesforce.py の find_tasks と同じ。
        """
        found: dict[str, Task] = {}
        for no in receipt_nos:
            for task in self._by_receipt.get(no, []):
                found[task.task_id] = task
        for customer_id in customer_ids:
            for task in self._by_customer.get(customer_id, []):
                found[task.task_id] = task
        return list(found.values())

    def find_contacts(self, customer_ids: list[str]) -> dict[str, list[str]]:
        """お客様ID（空でないもの）ごとの、コンタクトの Id。"""
        return {
            customer_id: self._contacts[customer_id]
            for customer_id in customer_ids
            if customer_id in self._contacts
        }


# 突き合わせに使う列。数値のセルだと先頭の 0 が消え、タスクを見つけられずに二重に作る
TEXT_COLUMNS = [TASK_KEY, TASK_CUSTOMER_CODE, CONTACT_CUSTOMER_CODE]


def _created_date(value: object, number: int) -> dt.date:
    """作成日時のセルを日付にする。日付のセルと、書き出したままの文字（2026-12-01T03:00:00.000Z）を読む。"""
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    try:
        return dt.date.fromisoformat(normalize(value)[:10].replace("/", "-"))
    except ValueError:
        raise ComkenError(
            f"Excel のテーブル「{TASK_TABLE}」の「{TASK_CREATED}」が日付として読めません"
            f"（{number} 行目: {value!r}）。\n"
            "対処: Salesforce から書き出したままの値"
            "（例: 2026-12-01T03:00:00.000Z）を貼ってください。"
        ) from None


def _read(excel: Excel, table: str, columns: list[str]) -> list[dict]:
    """テーブルを読み、要る見出しがそろっているか・突き合わせる列が文字かを確かめる。"""
    rows = excel.read_table(table)
    if missing := [column for column in columns if column not in rows.columns]:
        raise ComkenError(
            f"Excel のテーブル「{table}」に見出しがありません: {', '.join(missing)}\n"
            f"対処: 見出しを API 名（{', '.join(columns)}）にして書き出し直してください。"
        )
    for number, row in enumerate(rows, start=2):
        for column in TEXT_COLUMNS:
            if column in row and not isinstance(row[column], str):
                raise ComkenError(
                    f"Excel のテーブル「{table}」の「{column}」が数値になっています"
                    f"（{number} 行目: {row[column]!r}）。先頭の 0 が消えていることがあります。\n"
                    "対処: その列の書式を「文字列」にしてから、値を貼り直してください。"
                )
    return rows.to_rows()
