"""schedule-task-sync のエントリポイント。

既定は dry-run（Salesforce にタスクを作らず、判定をログと結果の CSV に出すだけ）。
CSV の結果「未送信」の案件を確かめてから、``src/constants.py`` の ``IS_DRY_RUN`` を False にする。
"""

import logging

from comken import comken_logger, dry_run
from comken.exceptions import ComkenError

from src.constants import IS_DRY_RUN
from src.run import run

logger = logging.getLogger(__name__)


def main() -> None:
    # IS_DRY_RUN が True なら、この中では Salesforce に何も書き込まれない
    with dry_run(IS_DRY_RUN):
        run()


if __name__ == "__main__":
    # ログを画面と logs フォルダに出す準備
    comken_logger.setup_local_logging()
    try:
        main()
    except ComkenError as error:
        # 原因と直し方が分かっているエラー。文をそのまま読めば対処できる
        logger.error("処理を中断しました: %s", error)
        raise
    except Exception:
        # 思いがけないエラー。調べられるよう、どこで起きたかもログに残す
        logger.exception("予期しないエラーが発生しました")
        raise
