"""作るタスクの中身（本文・作業会社・所有者）を、受付とマスタから組み立てる。"""

import datetime as dt
from typing import Any

from src.access import Masters, Receipt
from src.decide import SCHEDULE_SUBJECT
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


def build_task(receipt: Receipt, contact_id: str, masters: Masters) -> dict[str, Any]:
    """タスク2 に作るレコードを返す。マスタに無い値があれば ``MissingMasterError``。"""
    lead_days = _look_up(masters.lead_days, receipt.contractor, "工事委託会社")
    if receipt.base_date is None:
        raise MissingMasterError("基準日が空です")
    return {
        TASK_SUBJECT: SCHEDULE_SUBJECT,
        TASK_KEY: receipt.link_key,
        TASK_CONTACT: contact_id,
        TASK_BODY: appointment_note(receipt.base_date, lead_days),
        TASK_WORK_COMPANY: _look_up(masters.work_company_ids, receipt.work_company, "作業会社"),
        TASK_OWNER: _look_up(masters.owner_ids, receipt.team, "施工班"),
    }


def appointment_note(base_date: dt.date, lead_days: int) -> str:
    """本文。基準日から工事委託会社ごとの日数を空けた日以降にアポを取るよう書く。

    例: 基準日 1 月 1 日・日数 15 → 「1月16日以降にアポを取ってください。」
    """
    first_day = base_date + dt.timedelta(days=lead_days)
    return f"{first_day.month}月{first_day.day}日以降にアポを取ってください。"


def _look_up[T](master: dict[str, T], key: str, name: str) -> T:
    if key not in master:
        raise MissingMasterError(
            f"{name}「{key}」がマスタにありません" if key else f"{name}が空です"
        )
    return master[key]
