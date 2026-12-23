"""本番の API がまだ使えない間、対象のタスク2 を Excel の表から読む。

Salesforce から書き出したタスク2 を、ブックのテーブル「タスク」に貼っておく。見出しは API 名。
ブックもテーブルもタスク作成（src/create/excel_source.py）と共通で、要る列が少し違う。
API から読むときと同じタスクが対象になるよう、項目は main_task.py の TASK_FIELDS を使い、
条件は main_task.py の SOQL の WHERE と同じにする。

config.ini の ``[SALESFORCE] READ_FROM_EXCEL = true`` のときに使う。
"""

from pathlib import Path
from typing import Any

from comken import config
from comken.toolbox.excel import Excel

from src.result import cell_date, read_table
from src.salesforce import Task2

# テーブルに要る見出しは、SOQL の SELECT と同じ TASK_FIELDS
from src.switch.main_task import DONE_STATUSES, TASK_FIELDS


def read_ready_tasks(path: Path) -> list[dict[str, Any]]:
    """対象のタスクを、API から読むときと同じ {API 名: 値} の形で返す。"""
    # 連携キーは数値のセルだと先頭の 0 が消え、結果の CSV で案件を追えなくなる
    with Excel(path, read_only=True) as excel:
        rows = read_table(excel, Task2.TABLE, TASK_FIELDS, [Task2.LINK_KEY])
    return [
        {
            **{column: str(row[column]) for column in TASK_FIELDS},
            # API と同じ 2026-12-05 の形にする
            Task2.READY_DATE: cell_date(
                row[Task2.READY_DATE], Task2.TABLE, Task2.READY_DATE, number
            ).isoformat(),
        }
        for number, row in enumerate(rows, start=2)
        # 対象にする条件。src/switch/main_task.py の WHERE と同じ（足したらここにも足す）
        if row[Task2.READY_DATE]
        and config.SUBJECT.SCHEDULE in str(row[Task2.SUBJECT])
        and config.SUBJECT.BEFORE in str(row[Task2.SUBJECT])
        and any(
            word in str(row[Task2.SUBJECT]) for word in (config.SUBJECT.LINE, config.SUBJECT.TV)
        )
        and row[Task2.STATUS] not in DONE_STATUSES
    ]
