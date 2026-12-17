"""schedule-task-sync のエントリポイント。

既定は dry-run（Salesforce にタスクを作らず、判定をログと結果のリストに出すだけ）。
リストの「まだ作っていない」を確かめてから、本番では ``IS_DRY_RUN`` を False にして動かす。
"""

import logging

from comken import comken_logger, dry_run
from comken.exceptions import ComkenError

from src.run import run

logger = logging.getLogger(__name__)

# Salesforce にタスクを作るのは取り消しにくいので、既定は作らずに確かめるだけにする
IS_DRY_RUN = True


def main() -> None:
    with dry_run(IS_DRY_RUN):
        run()


if __name__ == "__main__":
    comken_logger.setup_local_logging()
    try:
        main()
    except ComkenError as error:
        logger.error("処理を中断しました: %s", error)
        raise
    except Exception:
        logger.exception("予期しないエラーが発生しました")
        raise
