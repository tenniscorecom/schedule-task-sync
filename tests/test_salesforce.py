"""Salesforce のタスク2・コンタクトの読み取り。"""

from typing import cast

from comken.toolbox.salesforce.client import SalesforceBase

from src.constants import TASK_OBJECT, TASK_STATUS
from src.salesforce import find_tasks
from tests.fakes import FakeSalesforce, task


class TestFindTasks:
    def test_status_of_task_is_taken(self) -> None:
        """タスクの状況が、判定に使う Task に入る。"""
        salesforce = FakeSalesforce(
            tasks=[task("T1", "012345678901", "C1", status="対応中")], contacts=[]
        )

        tasks = find_tasks(cast(SalesforceBase, salesforce), ["0123456789"], ["C1"])

        assert [found.status for found in tasks] == ["対応中"]

    def test_soql_asks_for_status(self) -> None:
        """比較できるために、SOQL に状況の項目が入っていることを確かめる。"""
        salesforce = FakeSalesforce(tasks=[], contacts=[])

        find_tasks(cast(SalesforceBase, salesforce), ["0123456789"], ["C1"])

        task_soqls = [soql for soql in salesforce.soqls if f"FROM {TASK_OBJECT}" in soql]
        assert task_soqls
        assert all(TASK_STATUS in soql for soql in task_soqls)
