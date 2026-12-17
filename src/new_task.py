"""作るタスクの中身（本文・作業会社・所有者）を、案件とマスタから組み立てる。"""

import datetime as dt
from typing import Any

from comken.core.dates import today

from src.access import Job, Masters
from src.decide import SCHEDULE_SUBJECT, SUBJECT_WORDS
from src.salesforce import (
    TASK_BODY,
    TASK_CONTACT,
    TASK_KEY,
    TASK_OWNER,
    TASK_SUBJECT,
    TASK_WORK_COMPANY,
)


class MissingMasterError(Exception):
    """マスタに無い値があって、タスクの中身を作れない。"""


def build_task(job: Job, contact_id: str, masters: Masters) -> dict[str, Any]:
    """タスク2 に作るレコードを返す。マスタに無い値があれば ``MissingMasterError``。"""
    lead_days = _look_up(masters.lead_days, job.contractor, "工事委託会社")
    return {
        TASK_SUBJECT: task_subject(job),
        TASK_KEY: job.link_key,
        TASK_CONTACT: contact_id,
        TASK_BODY: appointment_note(today(), lead_days),
        TASK_WORK_COMPANY: _look_up(masters.work_company_ids, job.work_company, "作業会社"),
        TASK_OWNER: _look_up(masters.owner_ids, job.team, "施工班"),
    }


def task_subject(job: Job) -> str:
    """件名。回線工事か光テレビかを後ろに書く（例: 日程調整依頼（回線））。

    TODO: 今あるタスクの件名に合わせて直す。
    """
    return f"{SCHEDULE_SUBJECT}（{SUBJECT_WORDS[job.work_type]}）"


def appointment_note(run_date: dt.date, lead_days: int) -> str:
    """本文。実行した日から、工事委託会社ごとの日数だけ後の日以降にアポを取るよう書く。

    例: 1 月 1 日に実行・日数 15 → 「1月16日以降にアポを取ってください。」
    TODO: 本文の文面は社内で決める。
    """
    first_day = run_date + dt.timedelta(days=lead_days)
    return f"{first_day.month}月{first_day.day}日以降にアポを取ってください。"


def _look_up[T](master: dict[str, T], key: str, name: str) -> T:
    if key not in master:
        raise MissingMasterError(
            f"{name}「{key}」がマスタにありません" if key else f"{name}が空です"
        )
    return master[key]
