"""タスク作成（src/create）と本アポ切替（src/switch）で共通の、結果のまとめ方。

- 結果の CSV の「結果」列の値（``Outcome``）と、件数のログと結果の CSV（``report``）
- 日付入りの名前で CSV を書く（``write_csv``。同じ日は上書き。dry-run でも書く）と、
  Salesforce を変える前に、その CSV を上書きできるかを確かめる（``check_writable``）

結果の 1 行（案件 1 件・タスク 1 件）は ``to_row()`` で CSV の 1 行（列名 → 値）を返す。
どの列を出すかは、それぞれの result_list.py が決める。
"""

import logging
from collections import Counter
from pathlib import Path
from typing import Any, Protocol

from comken.core.dates import today
from comken.core.table import Table
from comken.exceptions import ComkenError
from comken.runtime import dry_run, is_dry_run
from comken.toolbox.csv import CSV

logger = logging.getLogger(__name__)


class Outcome:
    """1 件をどうしたか。結果の CSV の「結果」列と、ログの件数。"""

    SUCCEEDED = "成功済み"  # 作った・変えた
    REJECTED = "失敗"  # Salesforce に断られた。理由は Salesforce が返した文
    UNKNOWN = "結果不明"  # 送ったが返事が無い。次の実行で分かる
    NOT_SENT = "未送信"  # 送っていない（dry-run・途中で止まった）
    # ── タスク作成だけが使う ──
    NOT_JUDGED = "未判定"  # 判定の前に止まった
    NOT_NEEDED = "作成不要"  # タスクがもうある・作らない決まり
    NEEDS_CHECK = "要確認"  # 作りたいが作れない。人が確かめて直す


# 人が見る必要がある結果。1 件でもあれば、件数を警告で出す
NEEDS_LOOK = frozenset({Outcome.REJECTED, Outcome.UNKNOWN, Outcome.NEEDS_CHECK})


class ResultRow(Protocol):
    """結果の 1 行（案件 1 件・タスク 1 件）。"""

    @property
    def outcome(self) -> str:
        """「結果」列の値（``Outcome`` のどれか）。件数のログにも使う。"""
        ...

    def to_row(self) -> dict[str, Any]:
        """CSV の 1 行（列名 → 値）。"""
        ...


def report(result: list[ResultRow], order: list[str], folder: Path, name: str) -> None:
    """結果ごとの件数を ``order`` の順にログへ出し、全部の行の結果を ``folder`` の CSV に書く。

    ``name`` は CSV の名前の日付より前（例: タスク作成結果）。行が 0 件なら書かない。
    """
    counts = Counter(row.outcome for row in result)
    for outcome in order:
        level = logging.WARNING if outcome in NEEDS_LOOK and counts[outcome] else logging.INFO
        logger.log(level, "[件数] %s: %d 件", outcome, counts[outcome])
    if path := write_csv([row.to_row() for row in result], folder, name):
        logger.info("結果の CSV を書きました（理由は CSV を見る）: %s", path)


def report_on_error(result: list[ResultRow], order: list[str], folder: Path, name: str) -> None:
    """止まったときの結果を出す。ここで失敗しても、止まった元のエラーを隠さない。"""
    try:
        report(result, order, folder, name)
    except Exception:
        logger.exception("止まった時点の結果を CSV に書けませんでした（止まった原因は次のエラー）")


def csv_path(folder: Path, name: str, *, mark_dry_run: bool = True) -> Path:
    """``write_csv`` が書くファイル。``{name}_{日付}.csv``（例: タスク作成結果_20261224.csv）。

    ``mark_dry_run`` なら、dry-run の結果だとファイル名だけで分かるよう、名前の最後に
    ``_dry-run`` を付ける（本番の結果を dry-run で上書きしない）。
    """
    suffix = "_dry-run" if mark_dry_run and is_dry_run() else ""
    return folder / f"{name}_{today():%Y%m%d}{suffix}.csv"


def check_writable(folder: Path, name: str, *, mark_dry_run: bool = True) -> None:
    """その日の CSV を上書きできるかを確かめる。ファイルは変えない。

    CSV は Salesforce を変えた後に書くので、Excel で開いたままだと、タスクは変わったのに
    結果（本アポ切替なら元に戻すための前の値）が残らない。そうならないよう、変える前に呼ぶ。
    """
    path = csv_path(folder, name, mark_dry_run=mark_dry_run)
    if not path.exists():
        return
    try:
        # 中身を変えずに、書き込み用に開けるかだけを見る（Excel で開いていると開けない）
        with path.open("r+b"):
            pass
    except PermissionError:
        raise _locked_error(path) from None


def write_csv(
    rows: list[dict[str, Any]], folder: Path, name: str, *, mark_dry_run: bool = True
) -> Path | None:
    """``csv_path`` のファイルに書き、書いたファイルを返す。

    同じ日にもう一度動かしたら、その日のファイルを上書きする（その日の最後の結果だけが残る）。
    行が 0 件なら書かず、その日の前の回のファイルも消す（前の回の結果を、今回のものと見誤らない）。
    送る前に中身を確かめるための CSV でもあるので、dry-run でも書く。
    行ごとに列が違っても（本文を変えないタスクがあるなど）、全部の行の列を書く（無い値は空）。
    """
    path = csv_path(folder, name, mark_dry_run=mark_dry_run)
    # 前の回の列と今回の列が違っても書けるよう、足し直さずに消してから書く
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        raise _locked_error(path) from None
    if not rows:
        return None
    # 列は、全部の行に出てくる順（1 行目の列だけにすると、ほかの行にしか無い列が消える）
    columns = list(dict.fromkeys(column for row in rows for column in row))
    table = Table(columns, [{column: row.get(column, "") for column in columns} for row in rows])
    with dry_run(False), CSV(path) as csv:
        csv.replace(table)
    return path


def _locked_error(path: Path) -> ComkenError:
    return ComkenError(
        f"同じ日の CSV を上書きできません: {path}\n"
        "対処: Excel などで開いていたら閉じて、もう一度動かしてください。"
    )
