"""受付に日程調整依頼タスク（タスク2）が無ければ作る。全体の流れ。

1. Access から受付とマスタを読む（施工班が空ならルート局から補う）
2. 受付 100 件ずつ、そのタスクとコンタクトを Salesforce から取り、受付ごとに判定する
3. 作る受付は、マスタから本文・作業会社・所有者を組み立て、まとめて作る
4. 判定をログに出し、人が直す受付（作れなかったもの）を CSV に書く
"""

import logging
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from comken import config
from comken.core.dates import now
from comken.core.types import Row
from comken.exceptions import SalesforceInsertError
from comken.runtime import is_dry_run
from comken.toolbox.access import AccessDatabase
from comken.toolbox.csv import CSV
from comken.toolbox.salesforce.client import SalesforceBase
from comken.toolbox.salesforce.sites import Solution

from src.access import RECEIPT_QUERY, WORK_TYPES, Masters, Receipt, read_masters, to_receipts
from src.decide import DONE_STATUSES, WORK_STATUSES, Status, decide
from src.new_task import MissingMasterError, build_task
from src.salesforce import TASK_OBJECT, Task, find_contacts, find_tasks

logger = logging.getLogger(__name__)

# 接続する組織。本番で動かすときは SALESFORCE_SANDBOX を False にする
SALESFORCE_SITE = Solution
SALESFORCE_SANDBOX = True

# 1 回の SOQL に並べる受付の数。SOQL は URL に載るので、長くしすぎると Salesforce に断られる
CHUNK_SIZE = 100


@dataclass
class Judgement:
    """受付 1 件の判定。"""

    receipt: Receipt
    status: str
    record: dict[str, Any] = field(default_factory=dict)  # 作るタスク
    task_id: str = ""  # 作ったタスク
    reason: str = ""  # 作れなかった理由


def run() -> list[Judgement]:
    """受付とタスクを突き合わせ、足りないタスクを作り、受付ごとの判定を返す。"""
    with AccessDatabase(config.FILES.ACCESS_PATH) as access:
        masters = read_masters(access)
        # ODBC で Oracle から直接読むようにするときは、ここで受付の表を取る
        receipts = to_receipts(access.read_table(RECEIPT_QUERY), masters)

    result: list[Judgement] = []
    with SALESFORCE_SITE(sandbox=SALESFORCE_SANDBOX) as salesforce:
        for start in range(0, len(receipts), CHUNK_SIZE):
            chunk = receipts[start : start + CHUNK_SIZE]
            customer_ids = [receipt.customer_id for receipt in chunk]
            tasks = find_tasks(salesforce, [receipt.receipt_no for receipt in chunk], customer_ids)
            contacts = find_contacts(salesforce, customer_ids)
            result += [judge(receipt, tasks, contacts, masters) for receipt in chunk]
        create_tasks(salesforce, result)

    log_result(result)
    write_failures(result, config.FILES.OUTPUT_FOLDER)
    return result


def judge(
    receipt: Receipt, tasks: list[Task], contacts: dict[str, list[str]], masters: Masters
) -> Judgement:
    """受付 1 件を判定し、作るならタスクの中身まで組み立てる。"""
    status, contact_id = decide(receipt, tasks, contacts)
    if status != Status.TO_CREATE:
        return Judgement(receipt, status)
    try:
        record = build_task(receipt, contact_id, masters)
    except MissingMasterError as error:
        return Judgement(receipt, Status.NO_MASTER, reason=str(error))
    return Judgement(receipt, Status.TO_CREATE, record=record)


def create_tasks(salesforce: SalesforceBase, result: list[Judgement]) -> None:
    """「作成対象」のタスクをまとめて作り、判定と作ったタスクの Id を書き込む。

    一部が断られても残りは作られるので、断られた受付だけ判定と理由を書く。
    作るタスクには連携キーを入れるので、作り終えたタスクは次の実行で「作成済み（連携キー）」になり、
    そのままやり直せる。
    """
    if is_dry_run():
        return  # 作らない。判定は「作成対象」のままログに出る

    targets = [row for row in result if row.status == Status.TO_CREATE]
    failures: dict[int, str] = {}  # 断られた行の位置 → 理由
    try:
        task_ids = salesforce.insert_many(TASK_OBJECT, [row.record for row in targets])
    except SalesforceInsertError as error:
        logger.error("%s", error)
        task_ids = error.record_ids
        failures = dict(error.failures)

    for index, row in enumerate(targets):
        if index in failures:
            row.status = Status.FAILED
            row.reason = failures[index]
        else:
            row.status = Status.CREATED
            row.task_id = task_ids[index]


def log_result(result: list[Judgement]) -> None:
    """作成済み以外を 1 件ずつ、最後に判定ごとの件数をログに出す。

    作る・作った受付は INFO、人が確かめて直す受付は WARNING で出す。
    """
    for row in result:
        if row.status in DONE_STATUSES:
            continue
        level = logging.INFO if row.status in WORK_STATUSES else logging.WARNING
        logger.log(
            level,
            "%s: 受付番号 %s / お客様ID %s %s",
            row.status,
            row.receipt.label,
            row.receipt.customer_id,
            row.task_id or row.reason,
        )
    for status, count in Counter(row.status for row in result).items():
        logger.info("[件数] %s: %d 件", status, count)


def write_failures(result: list[Judgement], folder: Path) -> None:
    """人が直す受付（作成済みでも、作る・作ったでもないもの）を CSV に書く。無ければ書かない。"""
    rows: list[Row] = [
        {
            "受付番号": row.receipt.receipt_no,
            "工事区分": WORK_TYPES[row.receipt.work_type],
            "お客様ID": row.receipt.customer_id,
            "判定": row.status,
            "理由": row.reason,
        }
        for row in result
        if row.status not in DONE_STATUSES | WORK_STATUSES
    ]
    if not rows:
        return
    path = folder / f"作れなかった受付_{now():%Y%m%d_%H%M%S}.csv"
    with CSV(path) as csv_file:
        csv_file.replace(rows)
    logger.warning("作れなかった受付を書きました: %d 件 %s", len(rows), path)
