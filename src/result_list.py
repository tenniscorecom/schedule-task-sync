"""結果のリスト（Excel）。クエリで取った案件を 1 件ずつ、タスクをどうしたかと理由を書く。"""

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from comken.core.dates import now
from comken.core.table import Table
from comken.runtime import dry_run
from comken.toolbox.excel import Excel

from src.access import Job
from src.decide import OUTCOMES

logger = logging.getLogger(__name__)

# リストの列。並びは write_result_list の rows と同じにする
COLUMNS = [
    "お客様ID",
    "新旧区分コード",
    "受付番号",
    "工事",
    "連携キー",
    "結果",
    "判定",
    "理由",
    "タスクID",
]


@dataclass
class Judgement:
    """案件 1 件の判定。"""

    job: Job
    status: str
    reason: str = ""
    task_id: str = ""  # 見つかったタスクか、作ったタスク
    record: dict[str, Any] = field(default_factory=dict)  # 作るタスク

    @property
    def outcome(self) -> str:
        """判定を大きく分けたもの（作った・作らなかった・作れなかった・まだ作っていない）。"""
        return OUTCOMES[self.status]


def write_result_list(result: list[Judgement], folder: Path) -> None:
    """全部の案件を書く。CSV だと Excel で開いたときに番号の先頭の 0 が消えるので、Excel にする。"""
    # 案件 1 件を 1 行にする
    rows = [
        [
            row.job.customer_id,
            row.job.old_new,
            row.job.receipt_no,
            row.job.work_type_name,
            row.job.link_key,
            row.outcome,
            row.status,
            row.reason,
            row.task_id,
        ]
        for row in result
    ]
    # 案件が 0 件なら、空のリストは作らない
    if not rows:
        return
    # 前のリストを上書きしないよう、ファイル名に日時を入れる
    path = folder / f"タスク作成結果_{now():%Y%m%d_%H%M%S}.xlsx"
    table = Table(COLUMNS, [dict(zip(COLUMNS, row, strict=True)) for row in rows])
    # 作る前に中身を確かめるためのリストでもあるので、dry-run でもファイルは書く
    with dry_run(False), Excel(path) as book:
        # 先に sheet() で名前を付ける（write だけだと、空の「Sheet」が前に残る）
        book.sheet("PY_タスク作成結果").freeze_panes("A2")
        book.write("PY_タスク作成結果", "PY_T_タスク作成結果", table)
    logger.info("結果のリストを書きました: %d 件 %s", len(rows), path)
