"""schedule-task-sync のエントリポイント。

既定は dry-run（Salesforce にタスクを作らず、判定をログと結果の CSV に出すだけ）。
CSV の結果「未送信」の案件を確かめてから、``config.ini`` の ``DRY_RUN`` を false にする。
"""

import logging
import sys

from comken import comken_logger, config, dry_run
from comken.exceptions import ComkenError, ConfigCreatedError

from src.run import read_bool_setting, run

logger = logging.getLogger(__name__)


def main() -> None:
    # DRY_RUN が true の間は、この中では Salesforce に何も書き込まれない
    with dry_run(read_bool_setting(config.RUN.DRY_RUN, "RUN.DRY_RUN")):
        run()


if __name__ == "__main__":
    # ログを画面と logs フォルダに出す準備
    comken_logger.setup_local_logging()
    try:
        main()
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
