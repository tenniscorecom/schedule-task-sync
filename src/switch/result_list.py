"""結果の CSV の 1 行。対象のタスクを 1 件ずつ、どうしたかと、変える前と後の中身を書く。"""

from dataclasses import dataclass
from typing import Any

from src.result import Outcome
from src.salesforce import Task2

# 書く CSV の名前（日付の前の部分）
RESULT_NAME = "本タスク切替結果"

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
    note: str = ""  # 中身を組み立てたときの注意（本文に追記しなかったなど）
    outcome: str = Outcome.NOT_SENT
    reason: str = ""  # Salesforce が返した理由など

    def to_row(self) -> dict[str, Any]:
        """結果の CSV の 1 行。変える項目は、変える前の値も残し、手で元へ戻せるようにする。"""
        line = {
            "タスクID": self.task["Id"],
            "連携キー": self.task[Task2.LINK_KEY],
            "工事準備完了日": self.task[Task2.READY_DATE],
            "結果": self.outcome,
            "理由": "：".join(part for part in (self.note, self.reason) if part),
        }
        # build_changes で変える項目の分だけ、前と後の列ができる
        for field, value in self.changes.items():
            name = FIELD_NAMES.get(field, field)
            # SELECT に無い項目は前の値が分からないので、空のまま誤解されないように書いておく
            line[f"前の{name}"] = self.task.get(field, "（SELECT に無いので不明）")
            line[f"後の{name}"] = value
        return line
