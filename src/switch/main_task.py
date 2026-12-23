"""どのタスクを（SOQL）、どう変えるか（変更後の中身）。直すのは、ほとんどこのファイルだけ。

上から、変える前のタスクを取る SOQL → 変えた後の中身、の順に並んでいる。
API 名は、タスク作成と共通の ``src/salesforce.py`` の先頭にある。
件名の言葉だけは ``config.ini`` の [SUBJECT] にある。所有者は変えない（元の人のまま）。
"""

from typing import Any

from comken import config
from comken.toolbox.salesforce.client import SalesforceBase

from src.salesforce import (
    TASK_BODY,
    TASK_KEY,
    TASK_OBJECT,
    TASK_READY_DATE,
    TASK_STATUS,
    TASK_SUBJECT,
    soql_list,
)

# ━━ 1. 変える前: 対象のタスクを取る SOQL ━━

# 終わったタスクの状況。この状況のタスクは対象にしない
DONE_STATUSES = ["完了", "取り下げ"]


def find_ready_tasks(salesforce: SalesforceBase) -> list[dict[str, Any]]:
    """対象のタスクを取る。1 件は {API 名: 値} の辞書で、そのまま build_changes に渡る。

    - 使う項目を増やす: SELECT に足す
    - 対象の条件を増やす: AND の行を足す。例:
        AND {TASK_READY_DATE} >= 2026-12-01     … この日以降だけ（日付に引用符は付けない）
        AND {TASK_READY_DATE} = LAST_N_DAYS:30  … 30 日前から今日まで
    """
    return list(
        salesforce.query_rows(f"""
SELECT Id, {TASK_KEY}, {TASK_READY_DATE}, {TASK_SUBJECT}, {TASK_BODY}, {TASK_STATUS}
FROM {TASK_OBJECT}
WHERE {TASK_READY_DATE} != null
AND {TASK_SUBJECT} LIKE '%{config.SUBJECT.SCHEDULE}%'
AND {TASK_SUBJECT} LIKE '%{config.SUBJECT.BEFORE}%'
AND ({TASK_SUBJECT} LIKE '%{config.SUBJECT.LINE}%' OR {TASK_SUBJECT} LIKE '%{config.SUBJECT.TV}%')
AND {TASK_STATUS} NOT IN ({soql_list(DONE_STATUSES)})
ORDER BY {TASK_READY_DATE}, Id
""")
    )


# ━━ 2. 変えた後: タスクに書き込む中身 ━━

# 本文。改行も含めて、見たままの形で入る。{今の本文} の後ろに追記する（消すと置き換えになる）。
# {工事準備完了日} は 2026/12/05 の形の日付になる
NEW_BODY = """
{今の本文}
工事の準備が完了しました（工事準備完了日: {工事準備完了日}）。
工事日の調整をお願いします。
"""


def build_changes(task: dict[str, Any]) -> dict[str, Any]:
    """左が変える項目、右が入れる値。ここに無い項目は変わらない。

    - 変える項目を増やす: 1 行足す（例: TASK_STATUS: "未着手",）。変える前の値も結果の CSV に
      残せるよう、同じ項目を上の SELECT にも足す
    """
    # 件名は言葉を置き換える。
    # 例: ■先行アポ 日程調整依頼(回線_ホーム) → ■本アポ 日程調整依頼(回線_ホーム)
    subject = task[TASK_SUBJECT].replace(config.SUBJECT.BEFORE, config.SUBJECT.AFTER)
    body = NEW_BODY.format(
        # Salesforce の日付は 2026-12-05 の形で届くので、2026/12/05 にする
        工事準備完了日=task[TASK_READY_DATE].replace("-", "/"),
        今の本文=task[TASK_BODY],
    ).strip()  # 前後の空の行を消す（今の本文が空のときも、先頭に空の行が残らない）
    return {
        TASK_SUBJECT: subject,
        TASK_BODY: body,
    }
