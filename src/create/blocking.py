"""日程調整依頼を作らない条件の表（先に片付けるタスク。電話コンサル・住所確認など）。

「この件名のタスクが、この状況で、この項目にこの言葉があったら作らない」を 1 行ずつ書く。
種類を増やす・条件を変えるときは、下の BLOCKING_RULES だけを直す。
"""

from dataclasses import dataclass, field

from comken.exceptions import ComkenError

from src.salesforce import Task2  # noqa: F401  下の表で Task2.BODY のように書くため

# 標準の状況（電話コンサルと同じ）。この間は日程調整依頼を作らない
STANDARD_STATUSES = ["対応中", "未着手"]


@dataclass(frozen=True, kw_only=True)
class BlockingRule:
    """作らない条件 1 行。書いた条件の全部に当たるタスクがあれば、日程調整依頼を作らない。"""

    # 件名に、このどれかの言葉がある。書かなければ件名は問わない
    subject: list[str] = field(default_factory=list)
    # 状況が、このどれか。書かなければ標準
    statuses: list[str] = field(default_factory=lambda: STANDARD_STATUSES)
    # 見る項目（Task2.○○）→ このどれかの言葉がある。項目を 2 つ以上書いたら、全部に当たること
    contains: dict[str, list[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        # [ ] を忘れると 1 文字ずつの言葉と見なされ、関係ないタスクでも作るのをやめてしまう
        if any(isinstance(x, str) for x in (self.subject, self.statuses, *self.contains.values())):
            raise ComkenError(
                f"src/create/blocking.py の表に、[ ] で囲んでいない言葉があります: {self}\n"
                '対処: subject=["電話コンサル"] のように、1 つだけでも [ ] で囲んでください。'
            )
        if not self.subject and not self.contains:
            # 状況だけだと、どのタスクにも当たってしまう
            raise ComkenError(
                f"src/create/blocking.py の表に、件名も項目も書いていない行があります: {self}\n"
                "対処: subject か contains を書いてください。"
            )


# どれか 1 行に当たれば作らない。書き方:
#   subject   件名の言葉（どれか）
#   statuses  状況（どれか）。書かなければ標準の「対応中・未着手」
#   contains  {見る項目: [言葉（どれか）]}。項目は src/salesforce.py の Task2 にあるもの。
#             無い項目は、先に Task2 へ API 名を 1 行足してから、ここに Task2.○○ と書く。
#             書いた項目は、自動で Salesforce から取る（Excel から読むときは、その見出しも要る）
#
# 例: 標準は電話コンサルと同じ。それとは別に、完了でも、内容に「聞き取り済み」か「確認済み」が
#     あれば作らない（同じ件名で 2 行書く）
#   BlockingRule(subject=["○○", "△△"]),
#   BlockingRule(
#       subject=["○○", "△△"],
#       statuses=["完了"],
#       contains={Task2.BODY: ["聞き取り済み", "確認済み"]},
#   ),
BLOCKING_RULES = [
    BlockingRule(subject=["電話コンサル", "住所確認"]),
]
