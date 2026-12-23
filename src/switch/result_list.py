"""結果の CSV と、Web から取り込む CSV。

結果の CSV には、対象のタスクを 1 件ずつ、どうしたかと、変える前と後の中身を書く。
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from comken.core.dates import now
from comken.runtime import dry_run, is_dry_run
from comken.toolbox.csv import CSV

from src.salesforce import TASK_BODY, TASK_KEY, TASK_READY_DATE, TASK_SUBJECT

# 「前の○○」「後の○○」の列に出す名前。ここに無い項目は API 名のまま出る
FIELD_NAMES = {TASK_SUBJECT: "件名", TASK_BODY: "本文"}


class Outcome:
    """タスク 1 件をどうしたか。結果の CSV の「結果」列と、ログの件数。"""

    CHANGED = "成功済み"  # 変えた
    REJECTED = "失敗"  # Salesforce に断られた。理由は Salesforce が返した文
    UNKNOWN = "結果不明"  # 送ったが返事が無い。変わっていれば、次の実行で対象から外れる
    NOT_SENT = "未送信"  # 送っていない（dry-run・前のタスクで止まった）


@dataclass
class Switch:
    """タスク 1 件の切り替え。"""

    task: dict[str, Any]  # 変える前のタスク（{API 名: 値}）
    changes: dict[str, Any]  # 書き込む項目と値
    outcome: str = Outcome.NOT_SENT
    reason: str = ""


def write_result_list(result: list[Switch], folder: Path) -> Path | None:
    """対象のタスクを全部 CSV に書き、書いたファイルを返す。対象が 0 件なら書かない。

    変える項目は、変える前の値も残し、手で元へ戻せるようにする。
    """
    if not result:
        return None
    rows = []
    for row in result:
        line = {
            "タスクID": row.task["Id"],
            "連携キー": row.task[TASK_KEY],
            "工事準備完了日": row.task[TASK_READY_DATE],
            "結果": row.outcome,
            "理由": row.reason,
        }
        # build_changes で変える項目の分だけ、前と後の列ができる
        for field, value in row.changes.items():
            name = FIELD_NAMES.get(field, field)
            # SELECT に無い項目は前の値が分からないので、空のまま誤解されないように書いておく
            line[f"前の{name}"] = row.task.get(field, "（SELECT に無いので不明）")
            line[f"後の{name}"] = value
        rows.append(line)
    # 前の結果を上書きしないよう、ファイル名に日時を入れる。
    # dry-run の結果は、ファイル名だけで本番の結果と見分けられるよう名前の最後に付ける
    suffix = "_dry-run" if is_dry_run() else ""
    path = folder / f"本タスク切替結果_{now():%Y%m%d_%H%M%S}{suffix}.csv"
    # 変える前に中身を確かめるための CSV でもあるので、dry-run でもファイルは書く
    with dry_run(False), CSV(path) as csv:
        csv.replace(rows)
    return path


def write_import_list(result: list[Switch], folder: Path) -> Path | None:
    """変える中身を、Salesforce の Web 画面（データインポートウィザード）で取り込む CSV に書く。

    見出しは API 名。Id が同じタスクを上書きする形で取り込む。対象が 0 件なら書かない。
    """
    if not result:
        return None
    path = folder / f"取り込む本タスク_{now():%Y%m%d_%H%M%S}.csv"
    # 取り込む前に中身を確かめるファイルなので、dry-run でも書く
    with dry_run(False), CSV(path) as csv:
        csv.replace([{"Id": row.task["Id"], **row.changes} for row in result])
    return path
