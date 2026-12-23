"""本番の API がまだ使えない間、対象のタスク2 を Excel の表から読む。

Salesforce から書き出したタスク2 を、ブックのテーブル「タスク」に貼っておく。見出しは API 名。
ブックもテーブルもタスク作成（src/create/excel_source.py）と共通で、要る列が少し違う。
API から読むときと同じタスクが対象になるよう、項目と条件は main_task.py の SOQL と同じにする。

config.ini の ``[SALESFORCE] READ_FROM_EXCEL = true`` のときに使う。
"""

import datetime as dt
from pathlib import Path
from typing import Any

from comken import config
from comken.exceptions import ComkenError
from comken.toolbox.excel import Excel

from src.salesforce import (
    TASK_BODY,
    TASK_KEY,
    TASK_READY_DATE,
    TASK_STATUS,
    TASK_SUBJECT,
    TASK_TABLE,
)
from src.switch.main_task import DONE_STATUSES

# テーブルに要る見出し（src/switch/main_task.py の SELECT と同じ。足したらここにも足す）
TASK_COLUMNS = ["Id", TASK_KEY, TASK_READY_DATE, TASK_SUBJECT, TASK_BODY, TASK_STATUS]


def read_ready_tasks(path: Path) -> list[dict[str, Any]]:
    """対象のタスクを、API から読むときと同じ {API 名: 値} の形で返す。"""
    with Excel(path, read_only=True) as excel:
        rows = excel.read_table(TASK_TABLE)
    if missing := [column for column in TASK_COLUMNS if column not in rows.columns]:
        raise ComkenError(
            f"Excel のテーブル「{TASK_TABLE}」に見出しがありません: {', '.join(missing)}\n"
            f"対処: 見出しを API 名（{', '.join(TASK_COLUMNS)}）にしてください。"
        )
    return [
        {
            **{column: str(row[column]) for column in TASK_COLUMNS},
            TASK_READY_DATE: _to_iso_date(row[TASK_READY_DATE], number),
        }
        for number, row in enumerate(rows, start=2)
        # 対象にする条件。src/switch/main_task.py の WHERE と同じ（足したらここにも足す）
        if row[TASK_READY_DATE]
        and config.SUBJECT.SCHEDULE in str(row[TASK_SUBJECT])
        and config.SUBJECT.BEFORE in str(row[TASK_SUBJECT])
        and any(word in str(row[TASK_SUBJECT]) for word in (config.SUBJECT.LINE, config.SUBJECT.TV))
        and row[TASK_STATUS] not in DONE_STATUSES
    ]


def _to_iso_date(value: object, number: int) -> str:
    """工事準備完了日のセルを、API と同じ 2026-12-05 の形にする。日付のセルと文字を読む。"""
    if isinstance(value, dt.datetime):
        return f"{value:%Y-%m-%d}"
    try:
        date = dt.datetime.strptime(str(value).strip().replace("/", "-"), "%Y-%m-%d")  # noqa: DTZ007
        return f"{date:%Y-%m-%d}"
    except ValueError:
        raise ComkenError(
            f"Excel のテーブル「{TASK_TABLE}」の「{TASK_READY_DATE}」が日付として読めません"
            f"（{number} 行目: {value!r}）。\n"
            "対処: 日付（例: 2026/12/05）にしてください。"
        ) from None
