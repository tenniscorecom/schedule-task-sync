"""テスト全体の前準備。"""

import pytest

import src.new_task as new_task_module
from src.access import LINE_WORK, TV_WORK


@pytest.fixture(autouse=True)
def new_task_ids(monkeypatch) -> None:
    """作るタスクの ID（src/new_task.py の先頭）は社内で入れる値で空なので、テスト用の値にする。"""
    monkeypatch.setattr(new_task_module, "NEW_RECORD_TYPE_ID", "RT1")
    monkeypatch.setattr(
        new_task_module, "NEW_WORK_CONTENTS_IDS", {LINE_WORK: "作業内容1", TV_WORK: "作業内容2"}
    )
