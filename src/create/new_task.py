"""作るタスクの中身を、案件（マスタから引いた値も入っている）から組み立てる。

状況・プライオリティ・アポイントステータスはこのファイルの先頭、件名は ``config.ini`` の
[SUBJECT]、本文とレコードタイプ・作業内容の ID は ``config.ini`` の [NEW_TASK] にある。
"""

import datetime as dt
from typing import Any

from comken import config
from comken.core.dates import today

from src.create.access import LINE_WORK, Job
from src.create.decide import Subjects
from src.salesforce import Task2
from src.text import fill

# 作るタスクの状況・プライオリティ・アポイントステータス
NEW_STATUS = "未着手"
NEW_PRIORITY = "至急"
NEW_APPOINT_STATUS = "アポ未"


class MissingMasterError(Exception):
    """マスタに無い値があって、タスクの中身を作れない。"""


def build_task(job: Job, contact_id: str, subjects: Subjects) -> dict[str, Any]:
    """タスク2 に作るレコードを返す。マスタに無い値があれば ``MissingMasterError``。"""
    settings = config.NEW_TASK
    # 工事委託会社ごとの、アポまで空ける日数
    lead_days = _look_up(job.lead_days, "工事委託会社", job.contractor)
    # 作業内容の ID は、回線工事と光テレビで違う
    work_contents_id = (
        settings.LINE_WORK_CONTENTS_ID
        if job.work_type == LINE_WORK
        else settings.TV_WORK_CONTENTS_ID
    )
    # 左が Salesforce の項目、右が入れる値。項目を増やすときは、ここに 1 行足す
    return {
        Task2.SUBJECT: subjects.new_subject(job.work_type),
        Task2.LINK_KEY: job.link_key,
        Task2.CONTACT: contact_id,
        Task2.BODY: _new_body(settings.BODY, lead_days),
        Task2.WORK_COMPANY: _look_up(job.work_company_id, "施工担当班", job.team),
        Task2.OWNER_ID: _look_up(job.owner_id, "管轄支店", job.branch),
        Task2.STATUS: NEW_STATUS,
        Task2.PRIORITY: NEW_PRIORITY,
        Task2.APPOINT_STATUS: NEW_APPOINT_STATUS,
        Task2.RECORD_TYPE_ID: settings.RECORD_TYPE_ID,
        Task2.WORK_CONTENTS: work_contents_id,
    }


def _new_body(template: object, lead_days: int) -> str:
    """本文。{日付} は、実行した日から工事委託会社ごとの日数だけ後の日（yyyy/mm/dd）。

    例: 2027/01/01 に実行・日数 15・本文「アポを{日付}以降でお願いします。」
    → 「アポを2027/01/16以降でお願いします。」
    """
    first_day = today() + dt.timedelta(days=lead_days)
    return fill(template, "[NEW_TASK] BODY", 日付=f"{first_day:%Y/%m/%d}")


def _look_up[T](value: T | None, name: str, key: str) -> T:
    """マスタから引いた値。無い（空）なら、空のまま作らずに知らせる。"""
    if value is None or value == "":
        raise MissingMasterError(
            f"{name}「{key}」がマスタに無いか、値が空です" if key else f"{name}が空です"
        )
    return value
