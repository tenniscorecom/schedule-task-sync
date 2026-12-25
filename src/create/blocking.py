"""先に片付けるタスク（電話コンサル・住所確認など）の一覧。

ここに当たるタスクがある間はアポを受け付けないため、日程調整依頼を作らない。
種類を増やす・状況を変えるときは、下の BLOCKING_RULES だけを直す。
"""

from dataclasses import dataclass

from comken.core.text import normalize

from src.create.find_tasks import Task


@dataclass(frozen=True, kw_only=True)
class BlockingRule:
    """先に片付けるタスク 1 種類。書いた条件の全部に当たるタスクが対象。"""

    statuses: list[str]  # この状況のどれかの間は、日程調整依頼を作らない
    subject: str = ""  # 件名にある言葉。書かなければ件名は問わない
    body: str = ""  # 内容（本文）にある言葉。書かなければ内容は問わない

    def matches(self, task: Task) -> bool:
        """タスクがこの種類に当たるか（全角・半角の違いは問わない）。"""
        return (
            task.status in [normalize(status) for status in self.statuses]
            and normalize(self.subject) in task.subject
            and normalize(self.body) in task.body
        )


# 1 行が 1 種類。どれか 1 行に当たれば、日程調整依頼を作らない。subject か body は必ず書く
# 書き方の例:
#   件名で見分ける      BlockingRule(subject="○○", statuses=["対応中"]),
#   内容で見分ける      BlockingRule(body="△△", statuses=["対応中", "未着手"]),
#   件名と内容の両方    BlockingRule(subject="○○", body="△△", statuses=["未着手"]),
BLOCKING_RULES = [
    BlockingRule(subject="電話コンサル", statuses=["対応中", "未着手"]),
    BlockingRule(subject="住所確認", statuses=["対応中", "未着手"]),
]
