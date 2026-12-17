"""案件に日程調整依頼タスク（タスク2）が無ければ作る。全体の流れ。

1. Access から案件とマスタを読む（光テレビも要る行は、回線工事と光テレビの 2 件になる）
2. 案件 200 件ずつ、そのタスクとコンタクトを Salesforce から取り、案件ごとに判定する
3. 作る案件は、マスタから本文・作業会社・所有者を組み立て、まとめて作る
4. 判定をログに出し、全部の案件の結果を Excel のリストに書く
"""

import logging
from collections import Counter

from comken.exceptions import SalesforceError, SalesforceInsertError
from comken.runtime import is_dry_run
from comken.toolbox.access import AccessDatabase
from comken.toolbox.salesforce.client import SalesforceBase

from src.access import Job, Masters, read_masters, to_jobs
from src.constants import (
    ACCESS_PATH,
    OUTPUT_FOLDER,
    RECEIPT_QUERY,
    SALESFORCE_SANDBOX,
    SALESFORCE_SITE,
    TASK_OBJECT,
)
from src.decide import Outcome, Status, decide
from src.new_task import MissingMasterError, build_task
from src.result_list import Judgement, write_result_list
from src.salesforce import Task, find_contacts, find_tasks

logger = logging.getLogger(__name__)

# 1 回に Salesforce へ聞く案件の数。1 つの受付番号が 2 件になることがある。
# SOQL は URL に載るので、長くしすぎると Salesforce に断られる
CHUNK_SIZE = 200
# 1 回に作るタスクの数。途中で通信が切れても、前の回までに作れた分は結果に残る
CREATE_SIZE = 200


def run() -> list[Judgement]:
    """案件とタスクを突き合わせ、足りないタスクを作り、案件ごとの判定を返す。"""
    # ── 1. Access から、マスタと案件を読む ──
    with AccessDatabase(ACCESS_PATH) as access:
        masters = read_masters(access)
        # ODBC で Oracle から直接読むようにするときは、ここで案件の表を取る
        jobs = to_jobs(access.read_table(RECEIPT_QUERY), masters)

    # ── 2. Salesforce の今のタスクと突き合わせ、案件ごとにどうするかを決める ──
    result: list[Judgement] = []
    with SALESFORCE_SITE(sandbox=SALESFORCE_SANDBOX) as salesforce:
        for start in range(0, len(jobs), CHUNK_SIZE):
            # 案件を 200 件ずつに区切り、その分のタスクとコンタクトをまとめて取る
            chunk = jobs[start : start + CHUNK_SIZE]
            customer_ids = [job.customer_id for job in chunk]
            tasks = find_tasks(salesforce, [job.receipt_no for job in chunk], customer_ids)
            contacts = find_contacts(salesforce, customer_ids)
            # 取ったタスクとコンタクトを使って、1 件ずつ判定する
            result += [judge(job, tasks, contacts, masters) for job in chunk]
        # 同じタスクを 2 つ作らないよう、連携キーが同じ案件を 1 件にしぼる
        mark_same_keys(result)
        # ── 3. 「作成対象」になった案件のタスクを作る ──
        try:
            create_tasks(salesforce, result)
        finally:
            # 途中で止まっても、そこまでに作ったタスクを後から追えるようにする
            # ── 4. 結果をログと Excel のリストに出す ──
            log_result(result)
            write_result_list(result, OUTPUT_FOLDER)
    return result


def judge(
    job: Job, tasks: list[Task], contacts: dict[str, list[str]], masters: Masters
) -> Judgement:
    """案件 1 件を判定し、作るならタスクの中身まで組み立てる。"""
    decision = decide(job, tasks, contacts, masters)
    # 作らない案件は、判定と理由だけを残して終わり
    if decision.status != Status.TO_CREATE:
        return Judgement(job, decision.status, decision.reason, decision.task_id)
    # 作る案件は、タスクに入れる中身をここで組み立てておく（まだ送らない）
    try:
        record = build_task(job, decision.contact_id, masters)
    except MissingMasterError as error:
        # 会社や施工班がマスタに無いと中身を決められないので、作らずに理由を残す
        return Judgement(job, Status.NO_MASTER, str(error))
    return Judgement(job, Status.TO_CREATE, record=record)


def mark_same_keys(result: list[Judgement]) -> None:
    """連携キーが同じ案件（お客様ID か新旧区分コードだけが違う）は、先の 1 件だけを作る。"""
    # ここまでに「作る」と決めた案件の連携キー
    link_keys: set[str] = set()
    for row in result:
        if row.status != Status.TO_CREATE:
            continue
        # 前の案件と同じ連携キーなら、こちらは作らない
        if row.job.link_key in link_keys:
            row.status = Status.SAME_KEY
        link_keys.add(row.job.link_key)


def create_tasks(salesforce: SalesforceBase, result: list[Judgement]) -> None:
    """「作成対象」のタスクをまとめて作り、判定と作ったタスクの Id を書き込む。

    一部が断られても残りは作られるので、断られた案件だけ判定と理由を書く。
    作るタスクには連携キーを入れるので、作り終えたタスクは次の実行で「作成済み（連携キー）」になり、
    そのままやり直せる。
    """
    if is_dry_run():
        return  # 作らない。判定は「作成対象」のままリストに出る

    # 「作成対象」の案件だけを、200 件ずつ Salesforce に送る
    targets = [row for row in result if row.status == Status.TO_CREATE]
    for start in range(0, len(targets), CREATE_SIZE):
        _create_chunk(salesforce, targets[start : start + CREATE_SIZE])


def _create_chunk(salesforce: SalesforceBase, targets: list[Judgement]) -> None:
    failures: dict[int, str] = {}  # 断られた行の位置 → 理由
    try:
        # 成功すると、送った順に、作ったタスクの Id が返る
        task_ids = salesforce.insert_many(TASK_OBJECT, [row.record for row in targets])
    except SalesforceInsertError as error:
        # 一部だけ断られた。作れた分の Id と、断られた分の理由を受け取る
        logger.error("%s", error)
        task_ids = error.record_ids
        failures = dict(error.failures)
    except SalesforceError as error:
        # 返事が来る前に切れると、Salesforce 側では作れていることがある
        for row in targets:
            row.status = Status.INTERRUPTED
            row.reason = str(error)
        raise

    # 案件ごとに、作れたか・断られたかを書き込む
    for index, row in enumerate(targets):
        if index in failures:
            row.status = Status.REJECTED
            row.reason = failures[index]
        else:
            row.status = Status.CREATED
            row.task_id = task_ids[index]


def log_result(result: list[Judgement]) -> None:
    """作った・作る案件と作れなかった案件を 1 件ずつ、最後に判定ごとの件数をログに出す。"""
    # 案件を 1 件ずつ出す。作る必要が無かった案件は数が多いので、件数だけにする
    for row in result:
        if row.outcome == Outcome.NOT_NEEDED:
            continue
        # 人が直す必要がある案件は、目立つように警告で出す
        level = logging.WARNING if row.outcome == Outcome.FAILED else logging.INFO
        logger.log(
            level,
            "%s: 受付番号 %s / お客様ID %s %s",
            row.status,
            row.job.label,
            row.job.customer_id,
            row.reason or row.task_id,
        )
    # 最後に、判定ごとの件数を出す
    for (outcome, status), count in Counter((row.outcome, row.status) for row in result).items():
        logger.info("[件数] %s: %s: %d 件", outcome, status, count)
