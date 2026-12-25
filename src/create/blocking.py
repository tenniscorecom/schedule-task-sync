"""先に片付けるタスク（電話コンサル・住所確認など）の一覧。

ここに当たるタスクがある間はアポを受け付けないため、日程調整依頼を作らない。
種類を増やす・状況を変えるときは、下の BLOCKING_RULES だけを直す。
"""

from dataclasses import dataclass, field

from comken.core.text import normalize

from src.create.find_tasks import Task

# 標準の状況（電話コンサルと同じ）。この間は日程調整依頼を作らない
STANDARD_STATUSES = ["対応中", "未着手"]


@dataclass(frozen=True, kw_only=True)
class BlockingRule:
    """先に片付けるタスク 1 種類。書いた条件の全部に当たるタスクが対象。"""

    subject: str = ""  # 件名にある言葉。書かなければ件名は問わない
    body: str = ""  # 内容（本文）にある言葉。書かなければ内容は問わない
    # この状況のどれかの間は作らない。書かなければ標準
    statuses: list[str] = field(default_factory=lambda: STANDARD_STATUSES)

    def matches(self, task: Task) -> bool:
        """タスクがこの種類に当たるか（全角・半角の違いは問わない）。"""
        return (
            task.status in [normalize(status) for status in self.statuses]
            and normalize(self.subject) in task.subject
            and normalize(self.body) in task.body
        )


# 1 行が 1 種類。どれか 1 行に当たれば、日程調整依頼を作らない。subject か body は必ず書く。
# statuses を書かなければ標準（STANDARD_STATUSES）。標準と違う種類だけ書く。書き方の例:
#   標準どおり            BlockingRule(subject="○○"),
#   状況だけが違う        BlockingRule(subject="○○", statuses=["対応中", "保留"]),
#   内容で見分ける        BlockingRule(body="△△"),
#   完了でも、内容に「聞き取り済み」とあれば作らない（標準の行に、もう 1 行足す）
#       BlockingRule(subject="○○"),
#       BlockingRule(subject="○○", body="聞き取り済み", statuses=["完了"]),
BLOCKING_RULES = [
    BlockingRule(subject="電話コンサル"),
    BlockingRule(subject="住所確認"),
]
