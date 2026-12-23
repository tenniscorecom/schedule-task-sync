"""本アポ切替のエントリポイント（タスク作成は main_create.py）。

既定は dry-run（Salesforce のタスクを変えず、対象をログと結果の CSV に出すだけ）。
CSV の結果「未送信」のタスクを確かめてから、``config.ini`` の ``SWITCH_DRY_RUN`` を false にする。

Salesforce に断られたタスク（結果「失敗」）が 1 件でもあれば、最後まで動かしたうえで
終了コード 1 で終わる（RPA から呼んだときに、成功と見分けられるように）。
"""

import logging
import sys

from comken import comken_logger, config, dry_run
from comken.exceptions import ComkenError, ConfigCreatedError

from src.switch.result_list import Outcome
from src.switch.run import run

logger = logging.getLogger(__name__)


def main() -> int:
    """終了コードを返す。断られたタスクがあれば 1、無ければ 0。"""
    # SWITCH_DRY_RUN が true の間は、この中では Salesforce に何も書き込まれない
    with dry_run(config.RUN.SWITCH_DRY_RUN):
        result = run()
    if failed := sum(row.outcome == Outcome.REJECTED for row in result):
        logger.error(
            "Salesforce に断られたタスクが %d 件あります（ほかは変えました）。"
            "結果の CSV の「理由」を見て直し、もう一度実行してください",
            failed,
        )
        return 1
    return 0


if __name__ == "__main__":
    # ログを画面と logs フォルダに出す準備
    comken_logger.setup_local_logging()
    try:
        exit_code = main()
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
