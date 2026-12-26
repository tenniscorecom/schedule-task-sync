"""社内で入れる Salesforce の内部 ID を調べ、CSV に書く（読むだけ。タスクは作らない・変えない）。

調べるのは、作るタスクに入れる 4 つ（``TARGETS``）。最近の日程調整依頼タスクで実際に使われて
いる値だけを、使われている数（回線工事と光テレビに分ける）と名前を付けて並べる。
ID はサンドボックスと本番で違うので、``config.ini`` の ``SALESFORCE.SANDBOX`` を変えて別々に調べる。
"""

import logging
from pathlib import Path
from typing import Any

from comken import config
from comken.exceptions import ComkenError
from comken.toolbox.salesforce.client import SalesforceBase
from comken.toolbox.salesforce.sites import Solution

from src.result import write_csv
from src.salesforce import Task2, soql_list

logger = logging.getLogger(__name__)

# 調べる項目 → 調べた ID を入れる場所
TARGETS = {
    Task2.RECORD_TYPE_ID: "config.ini の [NEW_TASK] RECORD_TYPE_ID",
    Task2.WORK_CONTENTS: "config.ini の [NEW_TASK] LINE_WORK_CONTENTS_ID・TV_WORK_CONTENTS_ID",
    Task2.WORK_COMPANY: "Access の TM_作業会社 の SalesforceID",
    Task2.OWNER_ID: "Access の TM_所有者 の SalesforceID",
}
# 使われている数を、何日前に作られたタスクまで数えるか
USED_DAYS = 90
# 今も入れられるものだけに名前を付ける条件（無効になったユーザーなどは入れられない）
CONDITIONS = {
    "RecordType": "AND IsActive = true",
    "User": "AND IsActive = true",
    "Group": "AND Type = 'Queue'",
}


def run() -> Path | None:
    """4 つの項目で使われている値を CSV に書き、書いたファイルを返す。"""
    folder = config.RESULT.OUTPUT_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    sandbox = config.SALESFORCE.SANDBOX
    words = {"回線工事": config.SUBJECT.LINE, "光テレビ": config.SUBJECT.TV}
    with Solution(sandbox=sandbox) as salesforce:
        rows = find_ids(salesforce, config.SUBJECT.SCHEDULE, words)
    if not rows:
        logger.warning(
            "%d 日以内の日程調整依頼タスクが見つからず、調べられませんでした。"
            "config.ini の SUBJECT の言葉が、実際の件名と合っているか確かめてください",
            USED_DAYS,
        )
        return None
    # どちらの組織の ID か、ファイル名だけで分かるようにする
    name = f"内部ID_{'サンドボックス' if sandbox else '本番'}"
    path = write_csv(rows, folder, name, mark_dry_run=False)
    logger.info("使われている内部 ID を CSV に書きました（%d 件）: %s", len(rows), path)
    return path


def find_ids(
    salesforce: SalesforceBase, schedule: str, words: dict[str, str]
) -> list[dict[str, Any]]:
    """CSV の行。項目ごとに、使われている数が多い順。

    ``schedule`` は件名の「日程調整依頼」、``words`` は工事の名前 → 件名の言葉。
    """
    task = salesforce.describe_object(Task2.OBJECT)
    fields = {field["name"]: field for field in task["fields"]}
    rows: list[dict[str, Any]] = []
    for field_name, place in TARGETS.items():
        if field_name not in fields:
            raise ComkenError(
                f"{Task2.OBJECT} に項目 {field_name} がありません（権限が無いときも同じ）。\n"
                "対処: src/salesforce.py の Task2 の API 名と、ログインするユーザーの権限を"
                "確かめてください。"
            )
        field = fields[field_name]
        used = {
            work: _count_used(salesforce, field_name, schedule, word)
            for work, word in words.items()
        }
        values = {value for counts in used.values() for value in counts}
        names = _names(salesforce, field, values) if values else {}
        found = [
            {
                "項目": field["label"],
                "API名": field_name,
                "種類": kind,
                "名前": name,
                "入れる値": value,
                **{f"使用数（{work}）": counts.get(value, 0) for work, counts in used.items()},
                "入れる場所": place,
            }
            for value in values
            for kind, name in [names.get(value, ("", "（今は入れられない。無効になったものなど）"))]
        ]
        found.sort(key=lambda row: (-sum(row[f"使用数（{work}）"] for work in words), row["名前"]))
        rows += found
    return rows


def _names(
    salesforce: SalesforceBase, field: dict[str, Any], values: set[str]
) -> dict[str, tuple[str, str]]:
    """使われている値の名前。値 →（種類, 名前）。

    参照項目なら参照先のレコードの名前、選択リストなら選択肢の表示名。
    """
    if field["type"] != "reference":
        return {
            choice["value"]: ("選択リスト", choice["label"])
            for choice in field["picklistValues"]
            if choice["active"]
        }
    names: dict[str, tuple[str, str]] = {}
    for object_name in field["referenceTo"]:
        target = salesforce.describe_object(object_name)
        # 名前の項目は Name とは限らないので、Salesforce に聞く
        name_field = next(item["name"] for item in target["fields"] if item["nameField"])
        for row in salesforce.query(f"""
SELECT Id, {name_field}
FROM {object_name}
WHERE Id IN ({soql_list(sorted(values))})
{CONDITIONS.get(object_name, "")}
"""):
            names[row["Id"]] = (target["label"], row[name_field])
    return names


def _count_used(
    salesforce: SalesforceBase, field_name: str, schedule: str, word: str
) -> dict[str, int]:
    """件名に ``schedule`` と ``word`` を含む最近のタスクで、値ごとに使われている数。"""
    rows = salesforce.query(f"""
SELECT {field_name}, COUNT(Id) used
FROM {Task2.OBJECT}
WHERE {Task2.CREATED_DATE} = LAST_N_DAYS:{USED_DAYS}
AND {Task2.SUBJECT} LIKE {soql_list([f"%{schedule}%"])}
AND {Task2.SUBJECT} LIKE {soql_list([f"%{word}%"])}
GROUP BY {field_name}
""")
    # 項目が空のタスクは数えない
    return {row[field_name]: row["used"] for row in rows if row[field_name]}
