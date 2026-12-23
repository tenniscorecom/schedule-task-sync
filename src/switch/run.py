"""工事準備完了日が入った日程調整依頼タスクを、本タスクに切り替える。全体の流れ。

0. 止まる原因（出力先・Salesforce へのログイン）を、先に確かめる
1. 工事準備完了日が入っていて、まだ切り替えていないタスクを Salesforce から取る
2. 件名・本文を 1 件ずつ書き換える
3. 結果ごとの件数をログに出し、全部のタスクの結果と変える前の中身を CSV に書く
   （途中で止まっても書く）

本番の API がまだ使えない間は、1 を Excel から読み、2 は Web から取り込む CSV に書く。
"""

import logging
from collections import Counter

from comken import config
from comken.exceptions import SalesforceError, SalesforceRequestError
from comken.runtime import is_dry_run
from comken.toolbox.salesforce.client import SalesforceBase
from comken.toolbox.salesforce.sites import Solution

from src.salesforce import TASK_OBJECT
from src.switch.excel_source import read_ready_tasks
from src.switch.main_task import build_changes, find_ready_tasks
from src.switch.result_list import Outcome, Switch, write_import_list, write_result_list

logger = logging.getLogger(__name__)

# ログに件数を出す順
OUTCOME_ORDER = [Outcome.CHANGED, Outcome.REJECTED, Outcome.UNKNOWN, Outcome.NOT_SENT]
# Salesforce 側の不調（5xx）。変わっていることもあるので「断られた」とは分ける
HTTP_SERVER_ERROR = 500


def run() -> list[Switch]:
    """対象のタスクを本タスクに切り替え、タスクごとの結果を返す。"""
    # ── 0. 止まる原因は、タスクを変える前に確かめる ──
    # 出力先は最後に使うので、先に作っておく（作れない場所なら、ここで止まる）
    config.RESULT.OUTPUT_FOLDER.mkdir(parents=True, exist_ok=True)
    if config.SALESFORCE.READ_FROM_EXCEL:
        # 本番の API がまだ使えない間: Salesforce に繋がず、Excel から読む
        tasks = read_ready_tasks(config.SALESFORCE.EXCEL_PATH)
        result = [Switch(task, build_changes(task)) for task in tasks]
        # 送らずに、Salesforce の Web 画面から取り込む CSV に書く（結果は「未送信」のまま）
        if path := write_import_list(result, config.RESULT.OUTPUT_FOLDER):
            logger.info("Web から取り込む CSV を書きました: %s", path)
        report(result)
        return result
    # ここでログインする（認証情報が無い・違うなら、ここで止まる）
    with Solution(sandbox=config.SALESFORCE.SANDBOX) as salesforce:
        # ── 1. 対象のタスクを取り、タスクごとに書き込む中身を組み立てる ──
        tasks = find_ready_tasks(salesforce)
        # 全部のタスクを「未送信」で先に並べておく。どこで止まっても、全部が CSV に残る
        result = [Switch(task, build_changes(task)) for task in tasks]
        try:
            # ── 2. 1 件ずつ書き換える ──
            # dry-run 中は変えない。結果は「未送信」のまま CSV に出る
            if not is_dry_run():
                for row in result:
                    switch_task(salesforce, row)
        except BaseException:
            # 途中で止まった（Ctrl+C も含む）。そこまでの結果を残してから、元のエラーで止まる
            _report_on_error(result)
            raise
    # ── 3. 結果をログと CSV に出す ──
    report(result)
    return result


def switch_task(salesforce: SalesforceBase, row: Switch) -> None:
    """タスク 1 件を書き換え、結果を書き込む。断られても、残りのタスクは続ける。"""
    # 返事を受け取るまでは「結果不明」。送っている間に Ctrl+C で止めても、このまま CSV に残る
    row.outcome = Outcome.UNKNOWN
    try:
        salesforce.update(TASK_OBJECT, row.task["Id"], row.changes)
    except SalesforceRequestError as error:
        row.reason = error.detail
        if error.status_code >= HTTP_SERVER_ERROR:
            # Salesforce 側では変わっていることがある。ほかのタスクも同じになるので止まる
            raise
        # このタスクだけ断られた（権限が無い、項目名が違うなど）
        row.outcome = Outcome.REJECTED
    except SalesforceError as error:
        # 返事が来る前に切れた。Salesforce 側では変わっていることがある
        row.reason = str(error)
        raise
    else:
        row.outcome = Outcome.CHANGED


def report(result: list[Switch]) -> None:
    """結果ごとの件数をログに出し、全部のタスクの結果を CSV に書く。"""
    counts = Counter(row.outcome for row in result)
    for outcome in OUTCOME_ORDER:
        # 人が見る必要がある結果は、1 件でもあれば警告で出す
        needs_look = outcome in (Outcome.REJECTED, Outcome.UNKNOWN)
        level = logging.WARNING if needs_look and counts[outcome] else logging.INFO
        logger.log(level, "[件数] %s: %d 件", outcome, counts[outcome])
    if path := write_result_list(result, config.RESULT.OUTPUT_FOLDER):
        logger.info("結果の CSV を書きました（理由は CSV を見る）: %s", path)


def _report_on_error(result: list[Switch]) -> None:
    """止まったときの結果を出す。ここで失敗しても、止まった元のエラーを隠さない。"""
    try:
        report(result)
    except Exception:
        logger.exception("止まった時点の結果を CSV に書けませんでした（止まった原因は次のエラー）")
