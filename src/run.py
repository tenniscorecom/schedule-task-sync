"""案件に日程調整依頼タスク（タスク2）が無ければ作る。全体の流れ。

1. Access から案件とマスタを読み、全部の案件を「未判定」として結果に並べる
   （光テレビも要る行は、回線工事と光テレビの 2 件になる）
2. 案件 500 件ずつ、そのタスクとコンタクトを Salesforce から取り、案件ごとに判定する
3. 作る案件は、マスタから本文・作業会社・所有者を組み立て、200 件ずつ作る
   （本番の API がまだ使えない間は、2 を Excel から読み、3 は Web から取り込む CSV に書く）
4. 結果ごとの件数をログに出し、全部の案件の結果を CSV に書く（途中で止まっても書く）
"""

import logging
from collections import Counter
from collections.abc import Callable
from functools import partial

from comken import config
from comken.exceptions import (
    SalesforceError,
    SalesforceInsertError,
    SalesforceRequestError,
)
from comken.runtime import is_dry_run
from comken.toolbox.access import AccessDatabase
from comken.toolbox.salesforce.client import SalesforceBase
from comken.toolbox.salesforce.sites import Solution

from src.access import Job, Masters, read_masters, to_jobs
from src.decide import Outcome, Status, Subjects, decide, read_subjects
from src.excel_source import ExcelSource
from src.new_task import MissingMasterError, build_task
from src.result_list import Judgement, write_import_list, write_result_list
from src.salesforce import TASK_OBJECT, Task, find_contacts, find_tasks

logger = logging.getLogger(__name__)

# 1 回に Salesforce へ聞く案件の数。1 つの受付番号が 2 件になることがある。
# SOQL は URL に載るので、長すぎる SOQL は src/salesforce.py で何回かに分けて聞く
CHUNK_SIZE = 500
# 1 回に作るタスクの数（Salesforce が 1 回で受け付ける上限）。
# 返事が来ずに作れたか分からなくなるのは、この 1 回分だけで済む
CREATE_SIZE = 200
# ログに件数を出す順
OUTCOME_ORDER = [
    Outcome.CREATED,
    Outcome.REJECTED,
    Outcome.UNKNOWN,
    Outcome.NOT_SENT,
    Outcome.NOT_JUDGED,
    Outcome.NOT_NEEDED,
    Outcome.NEEDS_CHECK,
]


def run() -> list[Judgement]:
    """案件とタスクを突き合わせ、足りないタスクを作り、案件ごとの判定を返す。"""
    # ── 1. Access から、マスタと案件を読む ──
    # 件名の言葉は先に読む（書き方が違えば、Access や Salesforce に繋ぐ前に止まる）
    subjects = read_subjects(config.SUBJECT)
    with AccessDatabase(config.ACCESS.DATABASE_PATH) as access:
        masters = read_masters(access)
        # 案件もマスタも Access から読む（マスタが Access にあるので、案件も Access 経由にする）
        jobs = to_jobs(access.read_table(config.ACCESS.RECEIPT_QUERY), masters)

    # 全部の案件を「未判定」で先に並べておく。どこで止まっても、全部の案件が CSV に残る
    result = [Judgement(job, Status.NOT_JUDGED) for job in jobs]
    try:
        if config.SALESFORCE.READ_FROM_EXCEL:
            # 本番の API がまだ使えない間: Salesforce に繋がず、Excel から読む
            source = ExcelSource(config.SALESFORCE.EXCEL_PATH)
            judge_all(source.find_tasks, source.find_contacts, result, masters, subjects)
            mark_same_keys(result)
            # 作るタスクは送らずに、Salesforce の Web 画面から取り込む CSV に書く
            if path := write_import_list(result, config.RESULT.OUTPUT_FOLDER):
                logger.info("Web から取り込むタスクの CSV を書きました: %s", path)
        else:
            with Solution(sandbox=config.SALESFORCE.SANDBOX) as salesforce:
                # ── 2. Salesforce の今のタスクと突き合わせ、案件ごとにどうするかを決める ──
                judge_all(
                    partial(find_tasks, salesforce),
                    partial(find_contacts, salesforce),
                    result,
                    masters,
                    subjects,
                )
                # 同じタスクを 2 つ作らないよう、連携キーが同じ案件を 1 件にしぼる
                mark_same_keys(result)
                # ── 3. 「作成対象」になった案件のタスクを作る ──
                create_tasks(salesforce, result)
    except BaseException:
        # 途中で止まった（Ctrl+C も含む）。そこまでの結果を残してから、元のエラーで止まる
        _report_on_error(result)
        raise
    # ── 4. 結果をログと CSV に出す ──
    report(result)
    return result


def judge_all(
    read_tasks: Callable[[list[str], list[str]], list[Task]],
    read_contacts: Callable[[list[str]], dict[str, list[str]]],
    result: list[Judgement],
    masters: Masters,
    subjects: Subjects,
) -> None:
    """500 件ずつ、タスクとコンタクトを取って判定し、結果の「未判定」を置き換える。"""
    for start in range(0, len(result), CHUNK_SIZE):
        chunk = [row.job for row in result[start : start + CHUNK_SIZE]]
        # 空のお客様ID は探しようがないので、ここで 1 回だけ除く
        customer_ids = [job.customer_id for job in chunk if job.customer_id]
        tasks = read_tasks([job.receipt_no for job in chunk], customer_ids)
        contacts = read_contacts(customer_ids)
        # 取ったタスクとコンタクトを使って、1 件ずつ判定する
        result[start : start + CHUNK_SIZE] = [
            judge(job, tasks, contacts, masters, subjects) for job in chunk
        ]


def judge(
    job: Job,
    tasks: list[Task],
    contacts: dict[str, list[str]],
    masters: Masters,
    subjects: Subjects,
) -> Judgement:
    """案件 1 件を判定し、作るならタスクの中身まで組み立てる。"""
    decision = decide(job, tasks, contacts, masters, subjects)
    # 作らない案件は、判定と理由だけを残して終わり
    if decision.status != Status.TO_CREATE:
        return Judgement(job, decision.status, decision.reason, decision.task_id)
    # 作る案件は、タスクに入れる中身をここで組み立てておく（まだ送らない）
    try:
        record = build_task(job, decision.contact_id, masters, subjects)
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
    """「作成対象」のタスクを 200 件ずつ作り、判定と作ったタスクの Id を書き込む。

    作るタスクには連携キーを入れるので、作れたタスクは次の実行で「作成済み（連携キー）」になる。
    そのため、作れたか分からない案件もこの実行では送り直さず、次の実行で確かめる。
    """
    if is_dry_run():
        return  # 作らない。判定は「作成対象」（結果は未送信）のまま CSV に出る

    targets = [row for row in result if row.status == Status.TO_CREATE]
    for start in range(0, len(targets), CREATE_SIZE):
        _create_chunk(salesforce, targets[start : start + CREATE_SIZE])


def _create_chunk(salesforce: SalesforceBase, targets: list[Judgement]) -> None:
    failures: dict[int, str] = {}  # 断られた行の位置 → Salesforce が返した理由
    try:
        # 成功すると、送った順に、作ったタスクの Id が返る
        task_ids = salesforce.insert_many(TASK_OBJECT, [row.record for row in targets])
    except SalesforceInsertError as error:
        # 一部だけ断られた。作れた分の Id と、断られた分の理由を受け取って次の 200 件へ進む
        task_ids = error.record_ids
        failures = dict(error.failures)
    except SalesforceError as error:
        # 4xx は要求ごと断られている（作られていない）。同じ理由で次も断られるので止まる
        if isinstance(error, SalesforceRequestError) and error.status_code < 500:
            _mark(targets, Status.REJECTED, error.detail)
        else:
            # 返事が来ない・5xx は、Salesforce 側では作れていることがある。送り直さずに止まる
            _mark(targets, Status.UNKNOWN, str(error))
        raise

    # 案件ごとに、作れたか・断られたかを書き込む
    for index, row in enumerate(targets):
        if index in failures:
            row.status = Status.REJECTED
            row.reason = failures[index]
        else:
            row.status = Status.CREATED
            row.task_id = task_ids[index]


def _mark(targets: list[Judgement], status: str, reason: str) -> None:
    for row in targets:
        row.status = status
        row.reason = reason


def report(result: list[Judgement]) -> None:
    """結果ごとの件数をログに出し、全部の案件の結果を CSV に書く。"""
    counts = Counter(row.outcome for row in result)
    for outcome in OUTCOME_ORDER:
        # 人が見る必要がある結果は、1 件でもあれば警告で出す
        needs_look = outcome in (Outcome.REJECTED, Outcome.UNKNOWN, Outcome.NEEDS_CHECK)
        level = logging.WARNING if needs_look and counts[outcome] else logging.INFO
        logger.log(level, "[件数] %s: %d 件", outcome, counts[outcome])
    if path := write_result_list(result, config.RESULT.OUTPUT_FOLDER):
        logger.info("結果の CSV を書きました（理由は CSV を見る）: %s", path)


def _report_on_error(result: list[Judgement]) -> None:
    """止まったときの結果を出す。ここで失敗しても、止まった元のエラーを隠さない。"""
    try:
        report(result)
    except Exception:
        logger.exception("止まった時点の結果を CSV に書けませんでした（止まった原因は次のエラー）")
