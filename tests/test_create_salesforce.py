"""Salesforce のタスク2・コンタクトの読み取り。"""

import datetime as dt
from typing import cast

from comken.core.dates import today
from comken.toolbox.salesforce.client import SalesforceBase

from src.create.find_tasks import find_tasks
from src.salesforce import TASK_OBJECT, TASK_STATUS
from tests.fakes import FakeSalesforce, task


class TestFindTasks:
    def test_status_of_task_is_taken(self) -> None:
        """タスクの状況が、判定に使う Task に入る。"""
        salesforce = FakeSalesforce(
            tasks=[task("T1", "012345678901", "C1", status="対応中")], contacts=[]
        )

        tasks = find_tasks(
            cast(SalesforceBase, salesforce),
            ["012345678901", "012345678902"],
            ["C1"],
            created_days=30,
        )

        assert [found.status for found in tasks] == ["対応中"]

    def test_soql_asks_for_status(self) -> None:
        """比較できるために、SOQL に状況の項目が入っていることを確かめる。"""
        salesforce = FakeSalesforce(tasks=[], contacts=[])

        find_tasks(
            cast(SalesforceBase, salesforce),
            ["012345678901", "012345678902"],
            ["C1"],
            created_days=30,
        )

        task_soqls = [soql for soql in salesforce.soqls if f"FROM {TASK_OBJECT}" in soql]
        assert task_soqls
        assert all(TASK_STATUS in soql for soql in task_soqls)

    def test_old_tasks_are_not_taken(self) -> None:
        """作成日が created_days 日より前のタスクは取らない（SOQL の LAST_N_DAYS）。"""
        old = (today() - dt.timedelta(days=31)).isoformat()
        edge = (today() - dt.timedelta(days=30)).isoformat()
        salesforce = FakeSalesforce(
            tasks=[
                task("OLD", "012345678901", "C1", created=old),
                task("EDGE", "012345678902", "C1", created=edge),
            ],
            contacts=[],
        )

        tasks = find_tasks(
            cast(SalesforceBase, salesforce),
            ["012345678901", "012345678902"],
            ["C1"],
            created_days=30,
        )

        assert [found.task_id for found in tasks] == ["EDGE"]
        assert all("CreatedDate = LAST_N_DAYS:30 AND (" in soql for soql in salesforce.soqls)
