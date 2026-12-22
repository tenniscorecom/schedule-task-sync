"""作るタスクの中身を、案件とマスタから組み立てる。

本文はこのファイルの先頭、件名は ``config.ini`` の [SUBJECT] にある。
"""

import datetime as dt
from typing import Any

from comken.core.dates import today

from src.access import Job, Masters
from src.decide import Subjects
from src.salesforce import (
    TASK_BODY,
    TASK_CONTACT,
    TASK_KEY,
    TASK_OWNER,
    TASK_SUBJECT,
    TASK_WORK_COMPANY,
)

# 本文。{month} と {day} には「実行した日 + 工事委託会社ごとの日数」の月と日が入る
NEW_BODY = "{month}月{day}日以降にアポを取ってください。"


class MissingMasterError(Exception):
    """マスタに無い値があって、タスクの中身を作れない。"""


def build_task(job: Job, contact_id: str, masters: Masters, subjects: Subjects) -> dict[str, Any]:
    """タスク2 に作るレコードを返す。マスタに無い値があれば ``MissingMasterError``。"""
    # 工事委託会社ごとの、アポまで空ける日数
    lead_days = _look_up(masters.lead_days, job.contractor, "工事委託会社")
    # 左が Salesforce の項目、右が入れる値。項目を増やすときは、ここに 1 行足す
    return {
        TASK_SUBJECT: subjects.new_subject(job.work_type),
        TASK_KEY: job.link_key,
        TASK_CONTACT: contact_id,
        TASK_BODY: _new_body(lead_days),
        TASK_WORK_COMPANY: _look_up(masters.work_company_ids, job.work_company, "作業会社"),
        TASK_OWNER: _look_up(masters.owner_ids, job.team, "施工班"),
    }


def _new_body(lead_days: int) -> str:
    """本文。日付は、実行した日から工事委託会社ごとの日数だけ後。

    例: 1 月 1 日に実行・日数 15 → 「1月16日以降にアポを取ってください。」
    """
    first_day = today() + dt.timedelta(days=lead_days)
    return NEW_BODY.format(month=first_day.month, day=first_day.day)


def _look_up[T](master: dict[str, T], key: str, name: str) -> T:
    # マスタに無い値は、空のまま作らずに知らせる
    if key not in master:
        raise MissingMasterError(
            f"{name}「{key}」がマスタに無いか、値が空です" if key else f"{name}が空です"
        )
    return master[key]
