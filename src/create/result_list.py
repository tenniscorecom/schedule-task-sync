"""結果の CSV。クエリで取った案件を 1 件ずつ、タスクをどうしたかと理由を書く。"""

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src.create.access import Job
from src.create.decide import OUTCOMES
from src.result import Outcome, write_csv

logger = logging.getLogger(__name__)

# 書く CSV の名前（日付の前の部分）
RESULT_NAME = "タスク作成結果"
IMPORT_NAME = "取り込むタスク"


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


def write_result_list(result: list[Judgement], folder: Path) -> Path | None:
    """全部の案件を CSV に書き、書いたファイルを返す。案件が 0 件なら書かない。"""
    rows = [
        {
            "お客様ID": row.job.customer_id,
            "受付番号": row.job.receipt_no,
            "カテゴリー": row.job.work_type_name,  # 回線工事か光テレビか
            "結果": row.outcome,
            "理由": row.detail,
        }
        for row in result
    ]
    return write_csv(rows, folder, RESULT_NAME)


def write_import_list(result: list[Judgement], folder: Path) -> Path | None:
    """作るタスクを、Salesforce の Web 画面（データインポートウィザード）で取り込む CSV に書く。

    見出しは API 名。取り込むときに項目の対応付けを確かめる。作るタスクが 0 件なら書かない。
    """
    records = [row.record for row in result if row.outcome == Outcome.NOT_SENT]
    return write_csv(records, folder, IMPORT_NAME, mark_dry_run=False)
