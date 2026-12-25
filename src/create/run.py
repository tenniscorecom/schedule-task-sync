"""案件に日程調整依頼タスク（タスク2）が無ければ作る。全体の流れ。

0. 止まる原因（出力先・その日の CSV を上書きできるか・Excel の中身・Salesforce へのログイン）を、
   先にまとめて確かめる
1. Access から案件とマスタを読み、全部の案件を「未判定」として結果に並べる
   （光テレビも要る行は、回線工事と光テレビの 2 件になる）
2. 案件 500 件ずつ、そのタスクとコンタクトを Salesforce から取り、案件ごとに判定する
3. 作る案件は、マスタから本文・作業会社・所有者を組み立てて作る（comken が 200 件ずつ送る）
   （本番の API がまだ使えない間は、2 を Excel から読み、3 は Web から取り込む CSV に書く）
4. 結果ごとの件数をログに出し、全部の案件の結果を CSV に書く（途中で止まっても書く）
"""

import datetime as dt
import logging
from collections.abc import Callable
from contextlib import ExitStack
from functools import partial

from comken import config
from comken.core.dates import today
from comken.core.text import normalize
from comken.exceptions import (
    ComkenError,
    SalesforceInsertError,
    SalesforceInsertStoppedError,
    SalesforceRequestError,
)
from comken.runtime import is_dry_run
from comken.toolbox.access import AccessDatabase
from comken.toolbox.salesforce.client import SalesforceBase
from comken.toolbox.salesforce.sites import Solution

from src.create.access import LINE_WORK, TV_WORK, Job, Masters, read_masters, to_jobs
from src.create.decide import Blocking, Status, Subjects, decide
from src.create.excel_source import ExcelSource
from src.create.find_tasks import Task, find_contacts, find_tasks
from src.create.new_task import MissingMasterError, build_task
from src.create.result_list import (
    IMPORT_NAME,
    RESULT_NAME,
    Judgement,
    write_import_list,
    write_result_list,
)
from src.result import Outcome, check_writable, report, report_on_error
from src.salesforce import Task2

logger = logging.getLogger(__name__)

# 1 回に Salesforce へ聞く案件の数。1 つの受付番号が 2 件になることがある。
# SOQL は URL に載るので、長すぎる SOQL は src/create/find_tasks.py で何回かに分けて聞く
CHUNK_SIZE = 500
# ログに件数を出す順
OUTCOME_ORDER = [
    Outcome.SUCCEEDED,
    Outcome.REJECTED,
    Outcome.UNKNOWN,
    Outcome.NOT_SENT,
    Outcome.NOT_JUDGED,
    Outcome.NOT_NEEDED,
    Outcome.NEEDS_CHECK,
]


def run() -> list[Judgement]:
    """案件とタスクを突き合わせ、足りないタスクを作り、案件ごとの判定を返す。"""
    # ── 0. 止まる原因は、Access を読む前にまとめて確かめる ──
    # （出力先・CSV・Excel の中身・Salesforce へのログイン。途中で止まると読み直しになる）
    subjects = Subjects(
        schedule=config.SUBJECT.SCHEDULE,
        words={LINE_WORK: config.SUBJECT.LINE, TV_WORK: config.SUBJECT.TV},
        new_format=config.SUBJECT.NEW,
    )
    blocking = Blocking(
        subject_words=_words("SUBJECT", config.BLOCKING.SUBJECT),
        body_words=_words("BODY", config.BLOCKING.BODY),
        statuses=_words("STATUS", config.BLOCKING.STATUS),
    )
    # 本文の後ろに付ける文（空でもよい）
    body_extra = config.NEW_TASK.BODY_EXTRA
    created_days = config.SALESFORCE.TASK_CREATED_DAYS
    # 出力先は最後に使うので、先に作っておく（作れない場所なら、ここで止まる）
    config.RESULT.OUTPUT_FOLDER.mkdir(parents=True, exist_ok=True)
    # その日の CSV を Excel で開いたままだと、タスクを作った後に結果を書けないので、先に止まる
    check_writable(config.RESULT.OUTPUT_FOLDER, RESULT_NAME)
    if config.SALESFORCE.READ_FROM_EXCEL:
        check_writable(config.RESULT.OUTPUT_FOLDER, IMPORT_NAME, mark_dry_run=False)
    with ExitStack() as stack:
        salesforce: SalesforceBase | None = None
        if config.SALESFORCE.READ_FROM_EXCEL:
            # 本番の API がまだ使えない間: Salesforce に繋がず、Excel から読む
            created_since = today() - dt.timedelta(days=created_days)
            source = ExcelSource(config.SALESFORCE.EXCEL_PATH, created_since)
            read_tasks, read_contacts = source.find_tasks, source.find_contacts
        else:
            # ここでログインする（認証情報が無い・違うなら、ここで止まる）
            salesforce = stack.enter_context(Solution(sandbox=config.SALESFORCE.SANDBOX))
            read_tasks = partial(find_tasks, salesforce, created_days=created_days)
            read_contacts = partial(find_contacts, salesforce)

        # ── 1. Access から、マスタと案件を読む ──
        with AccessDatabase(config.ACCESS.DATABASE_PATH) as access:
            masters = read_masters(access)
            # 案件もマスタも Access から読む（マスタが Access にあるので、案件も Access 経由にする）
            jobs = to_jobs(access.read_table(config.ACCESS.RECEIPT_QUERY), masters)

        # 全部の案件を「未判定」で先に並べておく。どこで止まっても、全部の案件が CSV に残る
        result = [Judgement(job, Status.NOT_JUDGED) for job in jobs]
        try:
            # ── 2. 今のタスクと突き合わせ、案件ごとにどうするかを決める ──
            judge_all(read_tasks, read_contacts, result, masters, subjects, blocking, body_extra)
            # 同じタスクを 2 つ作らないよう、連携キーが同じ案件を 1 件にしぼる
            mark_same_keys(result)
            # ── 3. 「作成対象」になった案件のタスクを作る ──
            if salesforce is None:
                # Excel から読んだときは送らずに、Salesforce の Web 画面から取り込む CSV に書く
                if path := write_import_list(result, config.RESULT.OUTPUT_FOLDER):
                    logger.info("Web から取り込むタスクの CSV を書きました: %s", path)
            else:
                create_tasks(salesforce, result)
        except BaseException:
            # 途中で止まった（Ctrl+C も含む）。そこまでの結果を残してから、元のエラーで止まる
            report_on_error(result, OUTCOME_ORDER, write_result_list, config.RESULT.OUTPUT_FOLDER)
            raise
    # ── 4. 結果をログと CSV に出す ──
    report(result, OUTCOME_ORDER, write_result_list, config.RESULT.OUTPUT_FOLDER)
    return result


def _words(key: str, value: object) -> list[str]:
    """[BLOCKING] の一覧を、タスクの件名・内容と比べられる形（全角・半角をそろえた形）にする。"""
    if not isinstance(value, list):
        # [ ] が無いと 1 文字ずつの言葉と見なされ、関係ないタスクでも作るのをやめてしまう
        raise ComkenError(
            f"config.ini の [BLOCKING] {key} が一覧になっていません（値: {value}）。\n"
            f"対処: {key} = [言葉1, 言葉2] のように [ ] で囲んでください。無ければ [] にします。"
        )
    return [normalize(word) for word in value]


def judge_all(
    read_tasks: Callable[[list[str], list[str]], list[Task]],
    read_contacts: Callable[[list[str]], dict[str, list[str]]],
    result: list[Judgement],
    masters: Masters,
    subjects: Subjects,
    blocking: Blocking,
    body_extra: str,
) -> None:
    """500 件ずつ、タスクとコンタクトを取って判定し、結果の「未判定」を置き換える。"""
    for start in range(0, len(result), CHUNK_SIZE):
        chunk = [row.job for row in result[start : start + CHUNK_SIZE]]
        # 空のお客様ID は探しようがないので、ここで 1 回だけ除く
        # 同じお客様ID が 2 つの案件（回線工事と光テレビ）に入ることがあり、そのままだと
        # 200 件ずつに分けたときに別の分割にまたがって同じコンタクトの Id が 2 回入り、
        # 「コンタクトが複数ある」になってタスクを作らない。順番を保ったまま重複を除く
        customer_ids = list(dict.fromkeys(job.customer_id for job in chunk if job.customer_id))
        tasks = read_tasks([job.link_key for job in chunk], customer_ids)
        contacts = read_contacts(customer_ids)
        # 取ったタスクとコンタクトを使って、1 件ずつ判定する
        result[start : start + CHUNK_SIZE] = [
            judge(job, tasks, contacts, masters, subjects, blocking, body_extra) for job in chunk
        ]


def judge(
    job: Job,
    tasks: list[Task],
    contacts: dict[str, list[str]],
    masters: Masters,
    subjects: Subjects,
    blocking: Blocking,
    body_extra: str,
) -> Judgement:
    """案件 1 件を判定し、作るならタスクの中身まで組み立てる。"""
    decision = decide(job, tasks, contacts, masters, subjects, blocking)
    # 作らない案件は、判定と理由だけを残して終わり
    if decision.status != Status.TO_CREATE:
        return Judgement(job, decision.status, decision.reason, decision.task_id)
    # 作る案件は、タスクに入れる中身をここで組み立てておく（まだ送らない）
    try:
        record = build_task(job, decision.contact_id, masters, subjects, body_extra)
    except MissingMasterError as error:
        # 引く値がマスタに無いと中身を決められないので、作らずに理由を残す
        return Judgement(job, Status.NO_MASTER, str(error))
    return Judgement(job, Status.TO_CREATE, record=record)


def mark_same_keys(result: list[Judgement]) -> None:
    """連携キーが同じ案件（お客様ID だけが違う）は、先の 1 件だけを作る。"""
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
    """「作成対象」のタスクを作り、判定と作ったタスクの Id を書き込む。

    comken の insert_many が 200 件ずつ送る。ある回が断られた・返事が来なかったら、そこで止まる
    （止まる前の回の結果は例外に載っている）。
    作るタスクには連携キーを入れるので、作れたタスクは次の実行で「作成済み（連携キー）」になる。
    そのため、作れたか分からない案件もこの実行では送り直さず、次の実行で確かめる。
    """
    if is_dry_run():
        return  # 作らない。判定は「作成対象」（結果は未送信）のまま CSV に出る

    targets = [row for row in result if row.status == Status.TO_CREATE]
    try:
        # 成功すると、送った順に、作ったタスクの Id が返る
        task_ids = salesforce.insert_many(Task2.OBJECT, [row.record for row in targets])
    except SalesforceInsertError as error:
        # 一部だけ断られた。ほかは作れている
        _write_results(targets, error.record_ids, dict(error.failures))
    except SalesforceInsertStoppedError as error:
        # 止まる前の回は結果が分かっている。止まった回より後ろは送っていない（未送信のまま）
        _write_results(targets, error.record_ids, dict(error.failures))
        stopped = targets[error.stopped_at : error.batch_end]
        cause = error.__cause__
        if error.maybe_created:
            # 返事が来ない・5xx は、Salesforce 側では作れていることがある。送り直さずに止まる
            _mark(stopped, Status.UNKNOWN, str(cause))
        else:
            # 4xx は要求ごと断られている（作られていない）。同じ理由で次も断られるので止まる
            reason = cause.detail if isinstance(cause, SalesforceRequestError) else str(cause)
            _mark(stopped, Status.REJECTED, reason)
        raise
    else:
        _write_results(targets, task_ids, {})


def _write_results(targets: list[Judgement], task_ids: list[str], failures: dict[int, str]) -> None:
    """結果が分かった案件（task_ids の数だけ）に、作れたか・断られたかを書き込む。"""
    for index, (row, task_id) in enumerate(zip(targets, task_ids, strict=False)):
        if index in failures:
            row.status = Status.REJECTED
            row.reason = failures[index]
        else:
            row.status = Status.CREATED
            row.task_id = task_id


def _mark(targets: list[Judgement], status: str, reason: str) -> None:
    for row in targets:
        row.status = status
        row.reason = reason
