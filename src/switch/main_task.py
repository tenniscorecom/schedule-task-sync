"""どのタスクを（SOQL）、どう変えるか（変更後の中身）。直すのは、ほとんどこのファイルだけ。

上から、変える前のタスクを取る SOQL → 変えた後の中身、の順に並んでいる。
API 名は、タスク作成と共通の ``src/salesforce.py`` の先頭にある。
件名の言葉だけは ``config.ini`` の [SUBJECT] にある。所有者は変えない（元の人のまま）。
"""

from typing import Any

from comken import config
from comken.toolbox.salesforce.client import SalesforceBase

from src.salesforce import Task2, soql_list

# ━━ 1. 変える前: 対象のタスクを取る SOQL ━━

# 取る項目。SOQL の SELECT にも、Excel から読むときに要る見出しにも、この一覧を使う
# （足すのはここだけ。src/switch/excel_source.py も同じ一覧を見る）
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
# 終わったタスクの状況。この状況のタスクは対象にしない
DONE_STATUSES = ["完了", "取り下げ"]
# アポイントステータスがこの値のタスクだけを対象にする
APPOINT_STATUS = "アポ未"
# ラインステータスがこのどれかのタスクだけを対象にする。仮の値なので、社内で直す
# （直すまでは、対象が 0 件になる）
LINE_STATUSES = ["仮の値"]


def target_subjects() -> list[str]:
    """対象にする件名（回線工事と光テレビ）。タスク作成と同じ [SUBJECT] NEW で組み立てる。"""
    words = config.SUBJECT
    return [words.NEW.format(日程調整=words.SCHEDULE, 工事=work) for work in (words.LINE, words.TV)]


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
    return list(
        salesforce.query_rows(f"""
SELECT {", ".join(TASK_FIELDS)}
FROM {Task2.OBJECT}
WHERE {Task2.READY_DATE} != null
AND ({Task2.SUBJECT} LIKE '%{line_subject}%' OR {Task2.SUBJECT} LIKE '%{tv_subject}%')
AND {Task2.SUBJECT} LIKE '%{config.SUBJECT.BEFORE}%'
AND {Task2.STATUS} NOT IN ({soql_list(DONE_STATUSES)})
AND {Task2.APPOINT_STATUS} = '{APPOINT_STATUS}'
AND {Task2.LINE_STATUS} IN ({soql_list(LINE_STATUSES)})
AND {Task2.CREATED_DATE} = LAST_N_DAYS:{config.SALESFORCE.TASK_CREATED_DAYS}
ORDER BY {Task2.READY_DATE}, Id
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
# 状況・プライオリティ（今の値が何でも、この値にする）
NEW_STATUS = "未着手"
NEW_PRIORITY = "至急"


def build_changes(task: dict[str, Any]) -> dict[str, Any]:
    """左が変える項目、右が入れる値。ここに無い項目は変わらない。

    - 変える項目を増やす: 1 行足す（例: Task2.APPOINT_STATUS: "アポ未",）。変える前の値も CSV に
      残せるよう、同じ項目を上の TASK_FIELDS にも足す
    """
    # 件名は言葉を置き換える。
    # 例: ■先行アポ 日程調整依頼(回線_ホーム) → ■本アポ 日程調整依頼(回線_ホーム)
    subject = task[Task2.SUBJECT].replace(config.SUBJECT.BEFORE, config.SUBJECT.AFTER)
    body = NEW_BODY.format(
        # Salesforce の日付は 2026-12-05 の形で届くので、2026/12/05 にする
        工事準備完了日=task[Task2.READY_DATE].replace("-", "/"),
        今の本文=task[Task2.BODY],
    ).strip()  # 前後の空の行を消す（今の本文が空のときも、先頭に空の行が残らない）
    return {
        Task2.SUBJECT: subject,
        Task2.BODY: body,
        Task2.STATUS: NEW_STATUS,
        Task2.PRIORITY: NEW_PRIORITY,
    }
