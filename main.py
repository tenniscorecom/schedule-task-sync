"""エントリポイント。引数ですることを選ぶ。

    python main.py create            タスク作成（src/create）の dry-run
    python main.py create --execute  タスクを本当に作る
    python main.py switch            本アポ切替（src/switch）の dry-run
    python main.py switch --execute  本当に切り替える
    python main.py ids               社内で入れる内部 ID の調査（src/find_ids.py。読むだけ）

どれにも、最後に ``--debug`` を付けられる（送った SOQL と、作る・変える値もログに出す）。

``--execute`` を付けなければ dry-run（Salesforce に何も書き込まず、判定をログと結果の CSV に
出すだけ）。CSV の結果「未送信」を確かめてから ``--execute`` を付ける。設定ファイルに置かないのは、
戻し忘れて、毎日動いているのに何も作られない・試すつもりで本当に作る、を防ぐため。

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
# 本当に Salesforce を変えるときだけ付ける引数
EXECUTE = "--execute"
# 送った SOQL と、作る・変える値も、ログ（画面と logs フォルダ）に出す引数。
# お客様ID などがログのファイルに残るので、確かめるときだけ付け、終わったらログを消す
DEBUG = "--debug"


def main(argv: list[str]) -> int:
    """引数で選んだ方を動かし、終了コードを返す。"""
    command, options = argv[0] if argv else "", argv[1:]
    # 引数が無い・違うときは、何も動かさず、使い方を出して終了コード 2 で終わる
    # （--execute の書き間違いを dry-run で動かすと、作ったつもりで何も作られない）
    known = len(set(options)) == len(options) and set(options) <= {EXECUTE, DEBUG}
    if command not in COMMANDS or not known:
        logger.error(
            "引数が違います: %s\n"
            "使い方: python main.py create（タスク作成） / python main.py switch（本アポ切替）"
            " / python main.py ids（内部 ID の調査）\n"
            "create と switch は、最後に --execute を付けたときだけ本当に Salesforce を変えます。"
            "--debug を付けると、送った SOQL と値もログに出します",
            " ".join(argv) or "（無し）",
        )
        return 2
    name, run_command = COMMANDS[command]
    # 開始も出す。終わりだけだと、固まったときにどこまで動いたか分からない
    logger.info("%sを始めます", name)
    # --execute が無ければ、この中では Salesforce に何も書き込まれない。
    # かかった時間は、途中で止まったときもログに出る
    with dry_run(EXECUTE not in options), Timer(f"{name}にかかった時間"):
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
    # --debug のときは、ログの準備より先にデバッグにする（準備のときに、出す細かさが決まる）
    with debug(DEBUG in sys.argv[1:]):
        # ログを画面と logs フォルダに出す準備
        comken_logger.setup_local_logging()
        try:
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
