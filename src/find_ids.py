"""社内で入れる Salesforce の内部 ID を調べ、CSV に書く（読むだけ。タスクは作らない・変えない）。

調べるのは、作るタスクに入れる 4 つ（``TARGETS``）。それぞれの候補を全部並べ、最近の
日程調整依頼タスクで何回使われているかを、回線工事と光テレビに分けて付ける。
使われている数が多いものが、入れる ID の候補になる。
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
    Task2.RECORD_TYPE_ID: "src/create/new_task.py の NEW_RECORD_TYPE_ID",
    Task2.WORK_CONTENTS: "src/create/new_task.py の NEW_WORK_CONTENTS_IDS",
    Task2.WORK_COMPANY: "Access の TM_作業会社 の SalesforceID",
    Task2.OWNER_ID: "Access の TM_所有者 の SalesforceID",
}
# 使われている数を、何日前に作られたタスクまで数えるか
USED_DAYS = 90
# 候補をしぼる条件（所有者になれるのは、有効なユーザーとキューだけ）
CONDITIONS = {"User": "WHERE IsActive = true", "Group": "WHERE Type = 'Queue'"}


def run() -> Path | None:
    """4 つの項目の候補と使われている数を CSV に書き、書いたファイルを返す。"""
    folder = config.RESULT.OUTPUT_FOLDER
    folder.mkdir(parents=True, exist_ok=True)
    sandbox = config.SALESFORCE.SANDBOX
    words = {"回線工事": config.SUBJECT.LINE, "光テレビ": config.SUBJECT.TV}
    with Solution(sandbox=sandbox) as salesforce:
        rows = find_ids(salesforce, config.SUBJECT.SCHEDULE, words)
    # どちらの組織の ID か、ファイル名だけで分かるようにする
    name = f"内部ID_{'サンドボックス' if sandbox else '本番'}"
    path = write_csv(rows, folder, name, mark_dry_run=False)
    logger.info("内部 ID の候補を CSV に書きました（%d 件）: %s", len(rows), path)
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
        candidates = (
            _record_types(task)
            if field_name == Task2.RECORD_TYPE_ID
            else _candidates(salesforce, field)
        )
        used = {
            work: _count_used(salesforce, field_name, schedule, word)
            for work, word in words.items()
        }
        # 使われているのに候補に無い値（無効になったユーザーなど）も、見落とさないよう並べる
        for value in {value for counts in used.values() for value in counts} - candidates.keys():
            candidates[value] = ("", "（候補に無い。無効になったものなど）")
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
            for value, (kind, name) in candidates.items()
        ]
        found.sort(key=lambda row: (-sum(row[f"使用数（{work}）"] for work in words), row["名前"]))
        rows += found
    return rows


def _record_types(task: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """タスク2 の有効なレコードタイプ。ID →（種類, 名前）。"""
    return {
        info["recordTypeId"]: ("レコードタイプ", info["name"])
        for info in task["recordTypeInfos"]
        # master は、レコードタイプを使わないときの仮のもの
        if info["active"] and not info["master"]
    }


def _candidates(salesforce: SalesforceBase, field: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """項目に入れられる値。値 →（種類, 名前）。

    参照項目なら参照先のレコードの ID、選択リストなら選択肢の値。
    """
    if field["type"] != "reference":
        return {
            choice["value"]: ("選択リスト", choice["label"])
            for choice in field["picklistValues"]
            if choice["active"]
        }
    candidates: dict[str, tuple[str, str]] = {}
    for object_name in field["referenceTo"]:
        target = salesforce.describe_object(object_name)
        # 名前の項目は Name とは限らないので、Salesforce に聞く
        name_field = next(item["name"] for item in target["fields"] if item["nameField"])
        for row in salesforce.query_rows(f"""
SELECT Id, {name_field}
FROM {object_name}
{CONDITIONS.get(object_name, "")}
"""):
            candidates[row["Id"]] = (target["label"], row[name_field])
    return candidates


def _count_used(
    salesforce: SalesforceBase, field_name: str, schedule: str, word: str
) -> dict[str, int]:
    """件名に ``schedule`` と ``word`` を含む最近のタスクで、値ごとに使われている数。"""
    rows = salesforce.query_rows(f"""
SELECT {field_name}, COUNT(Id) used
FROM {Task2.OBJECT}
WHERE {Task2.CREATED_DATE} = LAST_N_DAYS:{USED_DAYS}
AND {Task2.SUBJECT} LIKE {soql_list([f"%{schedule}%"])}
AND {Task2.SUBJECT} LIKE {soql_list([f"%{word}%"])}
GROUP BY {field_name}
""")
    # 項目が空のタスクは数えない
    return {row[field_name]: row["used"] for row in rows if row[field_name]}
