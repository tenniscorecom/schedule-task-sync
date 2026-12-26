"""どのタスクを（SOQL）、どう変えるか（変更後の中身）。直すのは、ほとんどこのファイルだけ。

上から、変える前のタスクを取る SOQL → 変えた後の中身、の順に並んでいる。
API 名は、タスク作成と共通の ``src/salesforce.py`` の先頭にある。
件名の言葉は ``config.ini`` の [SUBJECT]、本文に足す文は [SWITCH] にある。
所有者は変えない（元の人のまま）。
"""

from typing import Any

from comken import config
from comken.toolbox.salesforce.client import SalesforceBase

from src.salesforce import Task2, soql_list
from src.text import fill

# ━━ 1. 変える前: 対象のタスクを取る SOQL ━━

# 取る項目（SOQL の SELECT）
TASK_FIELDS = [
    "Id",
    Task2.LINK_KEY,
    Task2.READY_DATE,
    Task2.SUBJECT,
    Task2.BODY,
    Task2.STATUS,
    Task2.PRIORITY,
    Task2.APPOINT_STATUS,
    Task2.LINE_STATUS,
]
# 下の 3 つは、どれも値を何個でも並べられる（SOQL の IN になる）
# 終わったタスクの状況。この状況のタスクは対象にしない
DONE_STATUSES = ["完了", "取り下げ"]
# アポイントステータスがこのどれかのタスクだけを対象にする
APPOINT_STATUSES = ["アポ未"]
# ラインステータスがこのどれかのタスクだけを対象にする（選択肢の API の値）
LINE_STATUSES = ["申し込み受付中"]


def target_subjects() -> list[str]:
    """対象にする件名（回線工事と光テレビ）。タスク作成と同じ [SUBJECT] NEW で組み立てる。"""
    words = config.SUBJECT
    return [
        fill(words.NEW, "[SUBJECT] NEW", 日程調整=words.SCHEDULE, 工事=work)
        for work in (words.LINE, words.TV)
    ]


def find_ready_tasks(salesforce: SalesforceBase) -> list[dict[str, Any]]:
    """対象のタスクを取る。1 件は {API 名: 値} の辞書で、そのまま build_changes に渡る。

    見るのは、作成日が config.ini の [SALESFORCE] TASK_CREATED_DAYS 日前から今日までのタスクだけ。

    BEFORE の言葉（先行アポ）も条件に入れるのは、NEW に BEFORE が無いと、件名が変わらないまま
    実行のたびに本文だけが追記されるため。

    - 使う項目を増やす: 上の TASK_FIELDS に足す
    - 対象の条件を増やす: AND の行を足す。例:
        AND {Task2.READY_DATE} >= 2026-12-01     … この日以降だけ（日付に引用符は付けない）
        AND {Task2.READY_DATE} = LAST_N_DAYS:30  … 30 日前から今日まで
    """
    line_subject, tv_subject = target_subjects()
    return salesforce.query(f"""
SELECT {", ".join(TASK_FIELDS)}
FROM {Task2.OBJECT}
WHERE {Task2.READY_DATE} != null
AND ({Task2.SUBJECT} LIKE '%{line_subject}%' OR {Task2.SUBJECT} LIKE '%{tv_subject}%')
AND {Task2.SUBJECT} LIKE '%{config.SUBJECT.BEFORE}%'
AND {Task2.STATUS} NOT IN ({soql_list(DONE_STATUSES)})
AND {Task2.APPOINT_STATUS} IN ({soql_list(APPOINT_STATUSES)})
AND {Task2.LINE_STATUS} IN ({soql_list(LINE_STATUSES)})
AND {Task2.CREATED_DATE} = LAST_N_DAYS:{config.SALESFORCE.TASK_CREATED_DAYS}
ORDER BY {Task2.READY_DATE}, Id
""").to_rows()


# ━━ 2. 変えた後: タスクに書き込む中身 ━━

# 状況・プライオリティ（今の値が何でも、この値にする）
NEW_STATUS = "未着手"
NEW_PRIORITY = "至急"
# 本文（オーダー）に入る文字数の上限。足すと超えるタスクは、本文だけ変えない
# （件名・状況・プライオリティは変える）。社内で項目の設定を見て直す
BODY_MAX_LENGTH = 30000


def build_changes(task: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """変える項目と値（左が項目、右が入れる値。ここに無い項目は変わらない）と、注意を返す。

    注意は、結果の CSV の「理由」に出る（本文に追記しなかったなど。無ければ空）。

    - 変える項目を増やす: 1 行足す（例: Task2.APPOINT_STATUS: "アポ未",）。変える前の値も CSV に
      残せるよう、同じ項目を上の TASK_FIELDS にも足す
    """
    # 件名は言葉を置き換える（AFTER が空なら、BEFORE の言葉を消す）。
    # 例: ■【先行アポ現調省略不可】日程調整依頼(Typec_回線_ホーム) → 日程調整依頼(Typec_回線_ホーム)
    subject = task[Task2.SUBJECT].replace(config.SUBJECT.BEFORE, config.SUBJECT.AFTER)
    added = fill(
        config.SWITCH.BODY_ADD,
        "[SWITCH] BODY_ADD",
        # Salesforce の日付は 2026-12-05 の形で届くので、2026/12/05 にする
        工事準備完了日=task[Task2.READY_DATE].replace("-", "/"),
    )
    # 今の本文の後ろに、改行してから足す。今の本文が空なら、足す文だけになる
    body = f"{task[Task2.BODY]}\n{added}".strip()
    changes: dict[str, Any] = {Task2.SUBJECT: subject}
    note = ""
    if len(body) > BODY_MAX_LENGTH:
        # 本文は今のまま残し、ほかの項目だけ変える（本アポには切り替える）
        note = f"本文に足すと {BODY_MAX_LENGTH} 文字を超えるので、本文には追記していません"
    else:
        changes[Task2.BODY] = body
    changes |= {Task2.STATUS: NEW_STATUS, Task2.PRIORITY: NEW_PRIORITY}
    return changes, note
