"""社内で入れる内部 ID の調査。"""

from typing import Any, cast

import pytest
from comken.core.table import Table
from comken.exceptions import ComkenError
from comken.toolbox.salesforce.client import SalesforceBase

import src.find_ids as find_ids_module
from src.find_ids import find_ids
from src.salesforce import Task2
from tests.fakes import to_table, write_config

WORDS = {"回線工事": "回線", "光テレビ": "光テレビ"}


def _field(name: str, *targets: str, **extra: Any) -> dict[str, Any]:
    kind = "reference" if targets else "picklist"
    field = {"name": name, "label": name, "type": kind, "referenceTo": list(targets)}
    return field | {"nameField": False, "picklistValues": []} | extra


class FakeSalesforce:
    """describe と、名前・使用数の SOQL に答える偽の Salesforce。"""

    def __init__(self, **_: object) -> None:
        self.task_fields = [
            _field(Task2.RECORD_TYPE_ID, "RecordType"),
            _field(Task2.WORK_CONTENTS, "WorkContents__c"),
            _field(Task2.WORK_COMPANY, "Account"),
            _field(Task2.OWNER_ID, "Group", "User"),
        ]
        self.records = {
            "RecordType": {"R1": "先行アポ", "R2": "使っていない"},
            "WorkContents__c": {"W1": "回線", "W2": "光"},
            "Account": {"A1": "会社1"},
            "Group": {"G1": "キュー1"},
            "User": {"U1": "担当1"},
        }
        # （項目, 件名の言葉）→ 値ごとの数
        self.used: dict[tuple[str, str], dict[str, int]] = {
            (Task2.WORK_CONTENTS, "回線"): {"W1": 5, "": 3},
            (Task2.WORK_CONTENTS, "光テレビ"): {"W2": 7},
            (Task2.RECORD_TYPE_ID, "回線"): {"R1": 5},
            (Task2.OWNER_ID, "回線"): {"U9": 2, "U1": 1, "G1": 4},
        }
        self.soqls: list[str] = []

    def __enter__(self) -> "FakeSalesforce":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def describe_object(self, name: str) -> dict[str, Any]:
        if name != Task2.OBJECT:
            # 名前の項目が Name でないオブジェクトもある
            return {"label": name, "fields": [_field("Title__c", nameField=True)]}
        return {"fields": self.task_fields}

    def query(self, soql: str) -> Table:
        return to_table(self._rows(soql))

    def _rows(self, soql: str):
        self.soqls.append(soql)
        source = soql.split("FROM ")[1].split("\n")[0]
        if source != Task2.OBJECT:
            return iter(
                [
                    {"Id": i, "Title__c": n}
                    for i, n in self.records[source].items()
                    if f"'{i}'" in soql
                ]
            )
        field = soql.split("SELECT ")[1].split(",")[0]
        word = next(word for word in WORDS.values() if f"'%{word}%'" in soql)
        counts = self.used.get((field, word), {})
        return iter([{field: value, "used": count} for value, count in counts.items()])


def _find(salesforce: FakeSalesforce) -> list[dict[str, Any]]:
    return find_ids(cast(SalesforceBase, salesforce), "日程調整依頼", WORDS)


def _values(rows: list[dict[str, Any]], field: str) -> list[tuple]:
    return [
        (row["入れる値"], row["名前"], row["使用数（回線工事）"], row["使用数（光テレビ）"])
        for row in rows
        if row["API名"] == field
    ]


def test_used_values_are_listed_most_used_first() -> None:
    rows = _find(FakeSalesforce())

    assert _values(rows, Task2.WORK_CONTENTS) == [("W2", "光", 0, 7), ("W1", "回線", 5, 0)]


def test_unused_values_are_not_listed() -> None:
    """使われていないもの（R2・会社1）は並べない。"""
    rows = _find(FakeSalesforce())

    assert _values(rows, Task2.RECORD_TYPE_ID) == [("R1", "先行アポ", 5, 0)]
    assert _values(rows, Task2.WORK_COMPANY) == []


def test_owner_lists_queues_and_users_and_marks_unusable_ids() -> None:
    """無効になったユーザー（名前を引けない U9）は、今は入れられないと分かるように並べる。"""
    salesforce = FakeSalesforce()
    rows = _values(_find(salesforce), Task2.OWNER_ID)

    assert [(row[0], row[2]) for row in rows] == [("G1", 4), ("U9", 2), ("U1", 1)]
    assert "今は入れられない" in rows[1][1]
    assert any("WHERE Id IN ('G1', 'U1', 'U9')" in soql for soql in salesforce.soqls)
    assert any("FROM User\n" in soql and "AND IsActive = true" in soql for soql in salesforce.soqls)


def test_picklist_field_lists_used_choices() -> None:
    """作業内容が参照項目でなく選択リストのときは、使われている選択肢の値を並べる。"""
    salesforce = FakeSalesforce()
    choices = [
        {"value": "値1", "label": "表示1", "active": True},
        {"value": "値2", "label": "表示2", "active": True},
    ]
    salesforce.task_fields[1] = _field(Task2.WORK_CONTENTS, picklistValues=choices)
    salesforce.used = {(Task2.WORK_CONTENTS, "回線"): {"値1": 3}}

    assert _values(_find(salesforce), Task2.WORK_CONTENTS) == [("値1", "表示1", 3, 0)]


def test_missing_field_stops_with_its_name() -> None:
    salesforce = FakeSalesforce()
    del salesforce.task_fields[2]

    with pytest.raises(ComkenError, match=Task2.WORK_COMPANY):
        _find(salesforce)


@pytest.mark.parametrize(("sandbox", "name"), [("true", "サンドボックス"), ("false", "本番")])
def test_run_writes_csv_named_after_the_org(tmp_path, monkeypatch, sandbox, name) -> None:
    monkeypatch.setattr(find_ids_module, "config", write_config(tmp_path, sandbox=sandbox))
    monkeypatch.setattr(find_ids_module, "Solution", FakeSalesforce)

    path = find_ids_module.run()

    assert path is not None
    assert path.name.startswith(f"内部ID_{name}_")
    assert "W1" in path.read_text(encoding="utf-8-sig")


def test_run_writes_nothing_when_no_task_is_found(tmp_path, monkeypatch) -> None:
    salesforce = FakeSalesforce()
    salesforce.used = {}
    monkeypatch.setattr(find_ids_module, "config", write_config(tmp_path))
    monkeypatch.setattr(find_ids_module, "Solution", lambda **_: salesforce)

    assert find_ids_module.run() is None
