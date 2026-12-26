"""結果の CSV の 1 行。クエリで取った案件を 1 件ずつ、タスクをどうしたかと理由を書く。"""

from dataclasses import dataclass, field
from typing import Any

from src.create.access import Job
from src.create.decide import OUTCOMES

# 書く CSV の名前（日付の前の部分）
RESULT_NAME = "タスク作成結果"


@dataclass
class Judgement:
    """案件 1 件の判定。"""

    job: Job
    status: str
    reason: str = ""  # Salesforce が返した理由、マスタに無かった値など
    task_id: str = ""  # 見つかったタスクか、作ったタスク
    record: dict[str, Any] = field(default_factory=dict)  # 作るタスク

    @property
    def outcome(self) -> str:
        """判定を大きく分けたもの（成功済み・結果不明・未送信・未判定など）。"""
        return OUTCOMES[self.status]

    @property
    def detail(self) -> str:
        """CSV の「理由」列。判定・詳しい理由・タスクの Id を「：」でつなぐ。

        例: 「Salesforce に断られた：FIELD_INTEGRITY_EXCEPTION: …」
            「作成済み（連携キー）：タスク a0B…」
        """
        task = f"タスク {self.task_id}" if self.task_id else ""
        return "：".join(part for part in (self.status, self.reason, task) if part)

    def to_row(self) -> dict[str, Any]:
        """結果の CSV の 1 行。"""
        return {
            "お客様ID": self.job.customer_id,
            "受付番号": self.job.receipt_no,
            "カテゴリー": self.job.work_type_name,  # 回線工事か光テレビか
            "結果": self.outcome,
            "理由": self.detail,
        }
