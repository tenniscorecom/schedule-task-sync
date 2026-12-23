"""結果の CSV。クエリで取った案件を 1 件ずつ、タスクをどうしたかと理由を書く。"""

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from comken.core.dates import now
from comken.runtime import dry_run, is_dry_run
from comken.toolbox.csv import CSV

from src.create.access import Job
from src.create.decide import OUTCOMES, Outcome

logger = logging.getLogger(__name__)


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
    if not result:
        return None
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
    # 前の結果を上書きしないよう、ファイル名に日時を入れる。
    # dry-run の結果は、ファイル名だけで本番の結果と見分けられるよう名前の最後に付ける
    suffix = "_dry-run" if is_dry_run() else ""
    path = folder / f"タスク作成結果_{now():%Y%m%d_%H%M%S}{suffix}.csv"
    # 作る前に中身を確かめるための CSV でもあるので、dry-run でもファイルは書く
    with dry_run(False), CSV(path) as csv:
        csv.replace(rows)
    return path


def write_import_list(result: list[Judgement], folder: Path) -> Path | None:
    """作るタスクを、Salesforce の Web 画面（データインポートウィザード）で取り込む CSV に書く。

    見出しは API 名。取り込むときに項目の対応付けを確かめる。作るタスクが 0 件なら書かない。
    """
    records = [row.record for row in result if row.outcome == Outcome.NOT_SENT]
    if not records:
        return None
    path = folder / f"取り込むタスク_{now():%Y%m%d_%H%M%S}.csv"
    # 取り込む前に中身を確かめるファイルなので、dry-run でも書く
    with dry_run(False), CSV(path) as csv:
        csv.replace(records)
    return path
