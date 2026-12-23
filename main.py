"""エントリポイント。引数でタスク作成か本アポ切替かを選ぶ。

    python main.py create   タスク作成（src/create）
    python main.py switch   本アポ切替（src/switch）

既定は dry-run（Salesforce に何も書き込まず、判定をログと結果の CSV に出すだけ）。
CSV の結果「未送信」を確かめてから、``config.ini`` の ``DRY_RUN``（タスク作成）・
``SWITCH_DRY_RUN``（本アポ切替）を false にする。

Salesforce に断られたタスク（結果「失敗」）が 1 件でもあれば、最後まで動かしたうえで
終了コード 1 で終わる（RPA から呼んだときに、成功と見分けられるように）。
引数が無い・違うときは、使い方をログに出して終了コード 2 で終わる。
"""

import logging
import sys

from comken import comken_logger, config, dry_run
from comken.exceptions import ComkenError, ConfigCreatedError

from src.create.decide import Outcome as CreateOutcome
from src.create.run import run as run_create
from src.switch.result_list import Outcome as SwitchOutcome
from src.switch.run import run as run_switch

logger = logging.getLogger(__name__)


def create() -> int:
    """タスク作成。断られたタスクがあれば 1、無ければ 0。"""
    # DRY_RUN が true の間は、この中では Salesforce に何も書き込まれない
    with dry_run(config.RUN.DRY_RUN):
        result = run_create()
    failed = sum(row.outcome == CreateOutcome.REJECTED for row in result)
    return _exit_code(failed, "ほかは作りました")


def switch() -> int:
    """本アポ切替。断られたタスクがあれば 1、無ければ 0。"""
    # SWITCH_DRY_RUN が true の間は、この中では Salesforce に何も書き込まれない
    with dry_run(config.RUN.SWITCH_DRY_RUN):
        result = run_switch()
    failed = sum(row.outcome == SwitchOutcome.REJECTED for row in result)
    return _exit_code(failed, "ほかは変えました")


# 引数 → すること
COMMANDS = {"create": create, "switch": switch}


def main(argv: list[str]) -> int:
    """引数で選んだ方を動かし、終了コードを返す。"""
    # 引数が無い・違うときは、どちらも動かさず、使い方を出して終了コード 2 で終わる
    if len(argv) != 1 or argv[0] not in COMMANDS:
        logger.error(
            "引数が違います: %s\n"
            "使い方: python main.py create（タスク作成） / python main.py switch（本アポ切替）",
            " ".join(argv) or "（無し）",
        )
        return 2
    return COMMANDS[argv[0]]()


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
