"""作るタスクの中身を、案件とマスタから組み立てる。

本文・状況・レコードタイプ・作業内容の ID などの決まった値はこのファイルの先頭、
件名は ``config.ini`` の [SUBJECT]、本文の追加文は ``config.ini`` の [NEW_TASK] にある。
"""

import datetime as dt
from typing import Any

from comken.core.dates import today
from comken.exceptions import ComkenError

from src.access import LINE_WORK, TV_WORK, Job, Masters
from src.decide import Subjects
from src.salesforce import (
    TASK_APPOINT_STATUS,
    TASK_BODY,
    TASK_CONTACT,
    TASK_KEY,
    TASK_OWNER,
    TASK_PRIORITY,
    TASK_RECORD_TYPE,
    TASK_STATUS,
    TASK_SUBJECT,
    TASK_WORK_COMPANY,
    TASK_WORK_CONTENTS,
)

# 本文。{date} には「実行した日 + 工事委託会社ごとの日数」の日付が yyyy/mm/dd で入る。
# {extra} には config.ini の [NEW_TASK] BODY_EXTRA が入る（空なら何も付かない）
NEW_BODY = "アポを{date}以降でお願いします。{extra}"
# 作るタスクの状況・プライオリティ・アポイントステータス
NEW_STATUS = "未着手"
NEW_PRIORITY = "至急"
NEW_APPOINT_STATUS = "アポ未"
# 作るタスクのレコードタイプの ID。組織ごとに違う（サンドボックスと本番でも違う）ので、社内で入れる
NEW_RECORD_TYPE_ID = ""
# 作るタスクの作業内容の内部 ID（工事 → ID）。上と同じく社内で入れる
NEW_WORK_CONTENTS_IDS = {LINE_WORK: "", TV_WORK: ""}


def check_new_task_ids() -> None:
    """先頭の ID が空なら止まる。

    空のまま送ると、レコードタイプが組織の既定になったり、作業内容が空のタスクができたりする。
    """
    empty = [] if NEW_RECORD_TYPE_ID else ["NEW_RECORD_TYPE_ID"]
    empty += [
        f"NEW_WORK_CONTENTS_IDS の {work}"
        for work, value in NEW_WORK_CONTENTS_IDS.items()
        if not value
    ]
    if empty:
        raise ComkenError(
            f"src/new_task.py の {', '.join(empty)} が空です。\n"
            "対処: src/new_task.py の先頭に Salesforce の ID を書いてください。"
        )


class MissingMasterError(Exception):
    """マスタに無い値があって、タスクの中身を作れない。"""


def build_task(
    job: Job, contact_id: str, masters: Masters, subjects: Subjects, body_extra: str
) -> dict[str, Any]:
    """タスク2 に作るレコードを返す。マスタに無い値があれば ``MissingMasterError``。"""
    # 工事委託会社ごとの、アポまで空ける日数
    lead_days = _look_up(masters.lead_days, job.contractor, "工事委託会社")
    # 左が Salesforce の項目、右が入れる値。項目を増やすときは、ここに 1 行足す
    return {
        TASK_SUBJECT: subjects.new_subject(job.work_type),
        TASK_KEY: job.link_key,
        TASK_CONTACT: contact_id,
        TASK_BODY: _new_body(lead_days, body_extra),
        TASK_WORK_COMPANY: _look_up(masters.work_company_ids, job.work_company, "作業会社"),
        TASK_OWNER: _look_up(masters.owner_ids, job.team, "施工班"),
        TASK_STATUS: NEW_STATUS,
        TASK_PRIORITY: NEW_PRIORITY,
        TASK_APPOINT_STATUS: NEW_APPOINT_STATUS,
        TASK_RECORD_TYPE: NEW_RECORD_TYPE_ID,
        TASK_WORK_CONTENTS: NEW_WORK_CONTENTS_IDS[job.work_type],
    }


def _new_body(lead_days: int, extra: str) -> str:
    """本文。日付は、実行した日から工事委託会社ごとの日数だけ後。

    例: 2027/01/01 に実行・日数 15・追加文「5日開けて下さい。」
    → 「アポを2027/01/16以降でお願いします。5日開けて下さい。」
    """
    first_day = today() + dt.timedelta(days=lead_days)
    return NEW_BODY.format(date=f"{first_day:%Y/%m/%d}", extra=extra)


def _look_up[T](master: dict[str, T], key: str, name: str) -> T:
    # マスタに無い値は、空のまま作らずに知らせる
    if key not in master:
        raise MissingMasterError(
            f"{name}「{key}」がマスタに無いか、値が空です" if key else f"{name}が空です"
        )
    return master[key]
