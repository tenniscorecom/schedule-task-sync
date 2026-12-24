"""結果の CSV と、Web から取り込む CSV。

結果の CSV には、対象のタスクを 1 件ずつ、どうしたかと、変える前と後の中身を書く。
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.result import Outcome, write_csv
from src.salesforce import Task2

# 書く CSV の名前（日付の前の部分）
RESULT_NAME = "本タスク切替結果"
IMPORT_NAME = "取り込む本タスク"

# 「前の○○」「後の○○」の列に出す名前。ここに無い項目は API 名のまま出る
FIELD_NAMES = {
    Task2.SUBJECT: "件名",
    Task2.BODY: "本文",
    Task2.STATUS: "状況",
    Task2.PRIORITY: "プライオリティ",
}


@dataclass
class Switch:
    """タスク 1 件の切り替え。"""

    task: dict[str, Any]  # 変える前のタスク（{API 名: 値}）
    changes: dict[str, Any]  # 書き込む項目と値
    outcome: str = Outcome.NOT_SENT
    reason: str = ""


def write_result_list(result: list[Switch], folder: Path) -> Path | None:
    """対象のタスクを全部 CSV に書き、書いたファイルを返す。対象が 0 件なら書かない。

    変える項目は、変える前の値も残し、手で元へ戻せるようにする。
    """
    rows = []
    for row in result:
        line = {
            "タスクID": row.task["Id"],
            "連携キー": row.task[Task2.LINK_KEY],
            "工事準備完了日": row.task[Task2.READY_DATE],
            "結果": row.outcome,
            "理由": row.reason,
        }
        # build_changes で変える項目の分だけ、前と後の列ができる
        for field, value in row.changes.items():
            name = FIELD_NAMES.get(field, field)
            # SELECT に無い項目は前の値が分からないので、空のまま誤解されないように書いておく
            line[f"前の{name}"] = row.task.get(field, "（SELECT に無いので不明）")
            line[f"後の{name}"] = value
        rows.append(line)
    return write_csv(rows, folder, RESULT_NAME)


def write_import_list(result: list[Switch], folder: Path) -> Path | None:
    """変える中身を、Salesforce の Web 画面（データインポートウィザード）で取り込む CSV に書く。

    見出しは API 名。Id が同じタスクを上書きする形で取り込む。対象が 0 件なら書かない。
    """
    rows = [{"Id": row.task["Id"], **row.changes} for row in result]
    return write_csv(rows, folder, IMPORT_NAME, mark_dry_run=False)
