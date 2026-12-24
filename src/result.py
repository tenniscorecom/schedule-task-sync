"""タスク作成（src/create）と本アポ切替（src/switch）で共通の、結果のまとめ方と Excel の読み方。

- 結果の CSV の「結果」列の値（``Outcome``）と、件数のログ（``report``）
- 日付入りの名前で CSV を書く（``write_csv``。同じ日は上書き。dry-run でも書く）と、
  Salesforce を変える前に、その CSV を上書きできるかを確かめる（``check_writable``）
- API が使えない間に、書き出した Excel のテーブルを読む（``read_table``・``cell_date``）
"""

import datetime as dt
import logging
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from comken.core.dates import today
from comken.core.text import normalize
from comken.exceptions import ComkenError
from comken.runtime import dry_run, is_dry_run
from comken.toolbox.csv import CSV
from comken.toolbox.excel import Excel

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


class HasOutcome(Protocol):
    """結果の 1 行（案件 1 件・タスク 1 件）。``outcome`` が「結果」列になる。"""

    @property
    def outcome(self) -> str: ...


def report[T: HasOutcome](
    result: list[T],
    order: list[str],
    write_result_list: Callable[[list[T], Path], Path | None],
    folder: Path,
) -> None:
    """結果ごとの件数を ``order`` の順にログへ出し、全部の行の結果を ``folder`` の CSV に書く。"""
    counts = Counter(row.outcome for row in result)
    for outcome in order:
        level = logging.WARNING if outcome in NEEDS_LOOK and counts[outcome] else logging.INFO
        logger.log(level, "[件数] %s: %d 件", outcome, counts[outcome])
    if path := write_result_list(result, folder):
        logger.info("結果の CSV を書きました（理由は CSV を見る）: %s", path)


def report_on_error[T: HasOutcome](
    result: list[T],
    order: list[str],
    write_result_list: Callable[[list[T], Path], Path | None],
    folder: Path,
) -> None:
    """止まったときの結果を出す。ここで失敗しても、止まった元のエラーを隠さない。"""
    try:
        report(result, order, write_result_list, folder)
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
    行が 0 件なら書かず、その日の前の回のファイルも消す（取り込み用を二重に取り込まないため）。
    どれも送る前に中身を確かめるための CSV なので、dry-run でも書く。
    """
    path = csv_path(folder, name, mark_dry_run=mark_dry_run)
    # 前の回の列と今回の列が違っても書けるよう、足し直さずに消してから書く
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        raise _locked_error(path) from None
    if not rows:
        return None
    with dry_run(False), CSV(path) as csv:
        csv.replace(rows)
    return path


def _locked_error(path: Path) -> ComkenError:
    return ComkenError(
        f"同じ日の CSV を上書きできません: {path}\n"
        "対処: Excel などで開いていたら閉じて、もう一度動かしてください。"
    )


def read_table(
    excel: Excel, table: str, columns: list[str], text_columns: list[str]
) -> list[dict[str, Any]]:
    """Excel のテーブルを読み、要る見出しがそろっているか・突き合わせる列が文字かを確かめる。

    ``text_columns`` は数値のセルだと先頭の 0 が消える列（連携キー・カスタマーコード）。
    消えたまま突き合わせると、タスクを見つけられずに二重に作るので止まる。
    """
    rows = excel.read_table(table)
    if missing := [column for column in columns if column not in rows.columns]:
        raise ComkenError(
            f"Excel のテーブル「{table}」に見出しがありません: {', '.join(missing)}\n"
            f"対処: 見出しを API 名（{', '.join(columns)}）にして書き出し直してください。"
        )
    for number, row in enumerate(rows, start=2):
        for column in text_columns:
            if column in row and not isinstance(row[column], str):
                raise ComkenError(
                    f"Excel のテーブル「{table}」の「{column}」が数値になっています"
                    f"（{number} 行目: {row[column]!r}）。先頭の 0 が消えていることがあります。\n"
                    "対処: その列の書式を「文字列」にしてから、値を貼り直してください。"
                )
    return rows.to_rows()


def cell_date(value: object, table: str, column: str, number: int) -> dt.date:
    """日付のセルを日付にする。日付・日時のセルと、文字（2026/12/05・2026-12-01T03:00:00.000Z）を読む。

    ``number`` は Excel の行番号（読めないときのメッセージに出す）。
    """
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    text = normalize(value).replace("/", "-")
    try:
        # 書き出したままの値（2026-12-01T03:00:00.000Z）は、先頭の 10 文字が日付
        return dt.date.fromisoformat(text[:10])
    except ValueError:
        pass
    try:
        # 0 を付けない書き方（2026/1/5）
        return dt.datetime.strptime(text.split()[0] if text else text, "%Y-%m-%d").date()  # noqa: DTZ007
    except ValueError:
        raise ComkenError(
            f"Excel のテーブル「{table}」の「{column}」が日付として読めません"
            f"（{number} 行目: {value!r}）。\n"
            "対処: 日付（例: 2026/12/05）か、Salesforce から書き出したままの値"
            "（例: 2026-12-01T03:00:00.000Z）にしてください。"
        ) from None
