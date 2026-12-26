"""エントリポイント。引数ですることを選ぶ。

    python main.py create   タスク作成（src/create）
    python main.py switch   本アポ切替（src/switch）
    python main.py ids      社内で入れる内部 ID の調査（src/find_ids.py。読むだけ）

**dry-run かどうか・DEBUG のログを出すかは、引数ではなく、下の ``__main__`` の ``with`` で決める。**
このファイルを見れば、どちらで動くか分かるようにするため（引数は打ち間違える）。
公開しているこのリポジトリでは ``dry_run()``（Salesforce に何も書き込まず、判定をログと結果の CSV に
出すだけ）。本番で動かす社内のコピーだけ ``dry_run(False)`` にする。

Salesforce に断られたタスク（結果「失敗」）が 1 件でもあれば、最後まで動かしたうえで
終了コード 1 で終わる（RPA から呼んだときに、成功と見分けられるように）。
引数が無い・違うときは、使い方をログに出して終了コード 2 で終わる。
"""

import logging
import sys

from comken import comken_logger, debug, dry_run
from comken.core.timer import Timer
from comken.exceptions import ComkenError, ConfigCreatedError

from src.create.run import run as run_create
from src.find_ids import run as run_find_ids
from src.result import Outcome
from src.switch.run import run as run_switch

logger = logging.getLogger(__name__)


def create() -> int:
    """タスク作成。断られたタスクがあれば 1、無ければ 0。"""
    result = run_create()
    failed = sum(row.outcome == Outcome.REJECTED for row in result)
    return _exit_code(failed, "ほかは作りました")


def switch() -> int:
    """本アポ切替。断られたタスクがあれば 1、無ければ 0。"""
    result = run_switch()
    failed = sum(row.outcome == Outcome.REJECTED for row in result)
    return _exit_code(failed, "ほかは変えました")


def ids() -> int:
    """内部 ID の調査。Salesforce から読むだけ。"""
    run_find_ids()
    return 0


# 引数 →（ログに出す名前, すること）
COMMANDS = {
    "create": ("タスク作成", create),
    "switch": ("本アポ切替", switch),
    "ids": ("内部 ID の調査", ids),
}


def main(argv: list[str]) -> int:
    """引数で選んだ方を動かし、終了コードを返す。"""
    # 引数が無い・違うときは、何も動かさず、使い方を出して終了コード 2 で終わる
    # （前の --execute などを付けたままの呼び出しも、ここで止まる）
    if len(argv) != 1 or argv[0] not in COMMANDS:
        logger.error(
            "引数が違います: %s\n"
            "使い方: python main.py create（タスク作成） / python main.py switch（本アポ切替）"
            " / python main.py ids（内部 ID の調査）\n"
            "dry-run かどうかは引数ではなく、main.py の dry_run() で決めます",
            " ".join(argv) or "（無し）",
        )
        return 2
    command = argv[0]
    name, run_command = COMMANDS[command]
    # 開始も出す。終わりだけだと、固まったときにどこまで動いたか分からない
    logger.info("%sを始めます", name)
    # かかった時間は、途中で止まったときもログに出る
    with Timer(f"{name}にかかった時間"):
        return run_command()


def _exit_code(failed: int, others: str) -> int:
    if failed:
        logger.error(
            "Salesforce に断られたタスクが %d 件あります（%s）。"
            "結果の CSV の「理由」を見て直し、もう一度実行してください",
            failed,
            others,
        )
        return 1
    return 0


if __name__ == "__main__":
    # ━━ 動かし方はここで決める ━━
    # debug(False) … DEBUG のログは出さない。debug() にすると、送った SOQL と、作る・変える値も
    #                ログ（画面と logs フォルダ）に出す。お客様ID・本文がログのファイルに残るので、
    #                確かめ終わったら debug(False) に戻し、そのログを消す
    # dry_run()    … Salesforce に何も書き込まない。本番で動かす社内のコピーだけ
    #                dry_run(False) にする
    #
    # debug はログの準備より先に入る（準備のときに、出す細かさが決まる）。
    # dry_run はログの準備より後に入る（「dry-run で動かしています」をログに残すため）
    with debug(False):
        # ログを画面と logs フォルダに出す準備
        comken_logger.setup_local_logging()
        try:
            with dry_run():
                exit_code = main(sys.argv[1:])
        except ConfigCreatedError as error:
            # 初回実行（config.ini が example から作られた直後）は、案内だけ出して
            # 終了コード 1 で止まる。トレースバックは出さない（正常な手順なので）。
            logger.warning("%s", error)
            sys.exit(1)
        except ComkenError as error:
            # 原因と直し方が分かっているエラー。文をそのまま読めば対処できる
            logger.error("処理を中断しました: %s", error)
            raise
        except Exception:
            # 思いがけないエラー。調べられるよう、どこで起きたかもログに残す
            logger.exception("予期しないエラーが発生しました")
            raise
    sys.exit(exit_code)
