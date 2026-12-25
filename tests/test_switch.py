"""本アポ切替の main() と run(): 対象の絞り込み・書き換え・結果の CSV。Salesforce は偽物。"""

import csv
import datetime as dt
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import openpyxl
import pytest
from comken.core.config import Config
from comken.core.dates import today
from comken.core.table import Table as ComkenTable
from comken.exceptions import ComkenError, SalesforceError, SalesforceRequestError
from comken.runtime import is_dry_run
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table

import main as main_module
import src.switch.excel_source as excel_source_module
import src.switch.main_task as main_task_module
import src.switch.run as run_module
from src.create.decide import Subjects
from src.result import Outcome
from src.salesforce import Task2
from tests.fakes import opened_in_excel, to_table

BEFORE_SUBJECT = "◼︎先行アポ 日程調整依頼(回線_ホーム)"
AFTER_SUBJECT = "◼︎本アポ 日程調整依頼(回線_ホーム)"
EXAMPLE = Path(__file__).parent.parent / "config.ini.example"


class FakeSalesforce:
    """SOQL の条件で絞って返す偽の Salesforce。"""

    def __init__(self, tasks: list[dict[str, Any]]) -> None:
        self.tasks = tasks
        self.errors: dict[str, BaseException] = {}  # タスクの Id → 書き換えたときのエラー
        self.sandbox: object = None

    def __enter__(self) -> "FakeSalesforce":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def query(self, soql: str) -> ComkenTable:
        return to_table(self._rows(soql))

    def _rows(self, soql: str) -> Iterator[dict[str, Any]]:
        assert f"FROM {Task2.OBJECT}\n" in soql
        select = soql.split("FROM")[0]
        required = re.findall(rf"AND {Task2.SUBJECT} LIKE '%(.+?)%'", soql)
        for task in self.tasks:
            if f"{Task2.READY_DATE} != null" in soql and not task[Task2.READY_DATE]:
                continue
            subject = task[Task2.SUBJECT]
            if not all(word in subject for word in required):
                continue
            either = re.findall(rf"[(R] ?{Task2.SUBJECT} LIKE '%(.+?)%'", soql)
            if either and not any(word in subject for word in either):
                continue
            done = re.search(rf"AND {Task2.STATUS} NOT IN \((.+?)\)", soql)
            if done and f"'{task[Task2.STATUS]}'" in done[1].split(", "):
                continue
            if f"AND {Task2.APPOINT_STATUS} = 'アポ未'\n" in soql and (
                task[Task2.APPOINT_STATUS] != "アポ未"
            ):
                continue
            line = re.search(rf"AND {Task2.LINE_STATUS} IN \((.+?)\)", soql)
            if line and f"'{task[Task2.LINE_STATUS]}'" not in line[1].split(", "):
                continue
            created = re.search(rf"AND {Task2.CREATED_DATE} = LAST_N_DAYS:(\d+)\n", soql)
            if created and task[Task2.CREATED_DATE][:10] < _days_ago(int(created[1])):
                continue
            # SELECT に書いていない項目は返らない（書き忘れをテストで見つけるため）
            yield {field: value for field, value in task.items() if field in select}

    def update(self, object_name: str, record_id: str, data: dict[str, Any]) -> None:
        # dry-run 中に呼ばれたら、変えずに確かめるという約束が破れている
        assert not is_dry_run()
        assert object_name == Task2.OBJECT
        if record_id in self.errors:
            raise self.errors[record_id]
        next(task for task in self.tasks if task["Id"] == record_id).update(data)


def _days_ago(days: int) -> str:
    return (today() - dt.timedelta(days=days)).isoformat()


def _task(
    task_id: str,
    subject: str = BEFORE_SUBJECT,
    ready_date: str = "2026-12-05",
    created_days_ago: int = 0,
) -> dict[str, Any]:
    return {
        "Id": task_id,
        Task2.LINK_KEY: "012345678901",
        Task2.READY_DATE: ready_date,
        Task2.SUBJECT: subject,
        Task2.BODY: "元の本文\n2 行目",
        Task2.STATUS: "対応中",
        Task2.PRIORITY: "中",
        Task2.APPOINT_STATUS: "アポ未",
        Task2.LINE_STATUS: "対象",
        Task2.CREATED_DATE: _days_ago(created_days_ago) + "T03:00:00.000Z",
        "OwnerId": "前の人",
    }


def _read_csv(folder: Path, name: str = "本タスク切替結果") -> list[dict[str, str]]:
    (path,) = folder.glob(f"{name}_*.csv")
    with path.open(encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


@pytest.fixture
def setup(tmp_path, monkeypatch) -> Callable[..., FakeSalesforce]:
    """config.ini.example を ``replace`` の分だけ書き換えて使い、偽の Salesforce を返す。"""

    def _setup(*tasks: dict[str, Any], replace: dict[str, str] | None = None) -> FakeSalesforce:
        text = EXAMPLE.read_text(encoding="utf-8")
        for old, new in (replace or {}).items():
            assert f"\n{old}\n" in text
            text = text.replace(f"\n{old}\n", f"\n{new}\n")
        path = tmp_path / "config.ini"
        path.write_text(text, encoding="utf-8")
        config = Config(path)
        salesforce = FakeSalesforce(list(tasks))

        def fake_solution(*, sandbox: object) -> FakeSalesforce:
            salesforce.sandbox = sandbox
            return salesforce

        monkeypatch.setattr(run_module, "config", config)
        monkeypatch.setattr(main_task_module, "config", config)
        monkeypatch.setattr(excel_source_module, "config", config)
        monkeypatch.setattr(run_module, "Solution", fake_solution)
        # 本物の値は社内で入れるので、テストでは決まった値にする
        for module in (main_task_module, excel_source_module):
            monkeypatch.setattr(module, "LINE_STATUSES", ["対象", "対象2"])
        return salesforce

    return _setup


def test_changes_task_and_keeps_old_values(setup, tmp_path):
    """件名・本文・状況・プライオリティを変え、前の中身を CSV に残す。所有者は元の人のまま。"""
    salesforce = setup(_task("T1"))

    assert main_module.main(["switch", "--execute"]) == 0

    (changed,) = salesforce.tasks
    assert changed[Task2.SUBJECT] == AFTER_SUBJECT
    # 本文は、今の本文を残して後ろに追記する
    assert changed[Task2.BODY] == (
        "元の本文\n2 行目\n"
        "工事の準備が完了しました（工事準備完了日: 2026/12/05）。\n工事日の調整をお願いします。"
    )
    assert (changed[Task2.STATUS], changed[Task2.PRIORITY]) == ("未着手", "至急")
    assert changed["OwnerId"] == "前の人"
    (row,) = _read_csv(tmp_path / "output")
    assert row["結果"] == Outcome.SUCCEEDED
    assert row["連携キー"] == "012345678901"
    assert row["前の件名"] == BEFORE_SUBJECT
    assert row["前の本文"].splitlines() == ["元の本文", "2 行目"]
    assert (row["前の状況"], row["前のプライオリティ"]) == ("対応中", "中")
    assert row["後の件名"] == changed[Task2.SUBJECT]


def test_ignores_other_tasks(setup, tmp_path):
    """工事準備完了日が空のタスクと、日程調整依頼ではないタスクは触らない。"""
    salesforce = setup(_task("T1", ready_date=""), _task("T2", subject="請求の確認"))

    assert main_module.main(["switch", "--execute"]) == 0

    assert [task[Task2.BODY] for task in salesforce.tasks] == ["元の本文\n2 行目"] * 2
    assert not list((tmp_path / "output").iterdir())


def test_done_task_is_ignored(setup):
    """完了・取り下げのタスクは触らない。それ以外の状況と、状況が空のタスクは変える。"""
    statuses = ["完了", "取り下げ", "対応中", ""]
    salesforce = setup(
        *(_task(f"T{i}") | {Task2.STATUS: status} for i, status in enumerate(statuses))
    )

    main_module.main(["switch", "--execute"])

    assert [task[Task2.SUBJECT] for task in salesforce.tasks] == [
        BEFORE_SUBJECT,
        BEFORE_SUBJECT,
        AFTER_SUBJECT,
        AFTER_SUBJECT,
    ]


def test_only_recently_created_task_is_changed(setup):
    """作成日が TASK_CREATED_DAYS 日前まで（その日を含む）のタスクだけを変える。"""
    tasks = [_task("T1", created_days_ago=10), _task("T2", created_days_ago=11)]
    salesforce = setup(*tasks, replace={"TASK_CREATED_DAYS = 30": "TASK_CREATED_DAYS = 10"})

    main_module.main(["switch", "--execute"])

    assert [task[Task2.SUBJECT] for task in salesforce.tasks] == [AFTER_SUBJECT, BEFORE_SUBJECT]


def test_only_target_appoint_and_line_status_is_changed(setup):
    """アポ未で、ラインステータスが対象のどれかのタスクだけを変える（空は変えない）。"""
    salesforce = setup(
        _task("T1") | {Task2.LINE_STATUS: "対象2"},
        _task("T2") | {Task2.APPOINT_STATUS: "アポ済"},
        _task("T3") | {Task2.APPOINT_STATUS: ""},
        _task("T4") | {Task2.LINE_STATUS: "対象外"},
        _task("T5") | {Task2.LINE_STATUS: ""},
    )

    main_module.main(["switch", "--execute"])

    assert [task["Id"] for task in salesforce.tasks if task[Task2.SUBJECT] == AFTER_SUBJECT] == [
        "T1"
    ]


def test_second_run_does_not_change_again(setup):
    """切り替えたタスクは、次の実行で対象にならない（人が直した本文を上書きしない）。"""
    setup(_task("T1"))
    assert len(run_module.run()) == 1

    assert run_module.run() == []


def test_only_subject_with_before_word_is_changed(setup):
    """工事の名前などは残して言葉だけ置き換える。NEW の形でない件名は触らない。"""
    salesforce = setup(
        _task("T1", subject="◼︎先行アポ 日程調整依頼(光TV)"),
        _task("T2", subject="日程調整依頼(光TV)"),
        _task("T3", subject="◼︎先行アポ 請求の確認(光TV)"),
        _task("T4", subject="◼︎先行アポ 日程調整依頼(STB)"),
        _task("T5", subject="先行アポ 光TV 日程調整依頼"),
    )

    main_module.main(["switch", "--execute"])

    assert [task[Task2.SUBJECT] for task in salesforce.tasks] == [
        "◼︎本アポ 日程調整依頼(光TV)",
        "日程調整依頼(光TV)",
        "◼︎先行アポ 請求の確認(光TV)",
        "◼︎先行アポ 日程調整依頼(STB)",
        "先行アポ 光TV 日程調整依頼",
    ]


def test_subject_words_come_from_config(setup):
    salesforce = setup(
        _task("T1", subject="【仮】アポ依頼 電話"),
        replace={
            "SCHEDULE = 日程調整依頼": "SCHEDULE = アポ依頼",
            "BEFORE = 先行アポ": "BEFORE = 仮",
            "AFTER = 本アポ": "AFTER = 確定",
            "LINE = 回線_ホーム": "LINE = 電話",
            "NEW = ◼︎先行アポ {日程調整}({工事})": "NEW = 【仮】{日程調整} {工事}",
        },
    )

    main_module.main(["switch", "--execute"])

    assert salesforce.tasks[0][Task2.SUBJECT] == "【確定】アポ依頼 電話"


def test_new_without_before_word_changes_nothing(setup):
    """NEW に BEFORE が無ければ対象にしない（件名が変わらず、本文だけが毎回増えるため）。"""
    salesforce = setup(
        _task("T1", subject="日程調整依頼(光TV)"),
        replace={"NEW = ◼︎先行アポ {日程調整}({工事})": "NEW = {日程調整}({工事})"},
    )

    main_module.main(["switch", "--execute"])

    assert salesforce.tasks[0][Task2.BODY] == "元の本文\n2 行目"


def test_empty_body_has_no_blank_line(setup):
    salesforce = setup(_task("T1") | {Task2.BODY: ""})

    main_module.main(["switch", "--execute"])

    assert salesforce.tasks[0][Task2.BODY].startswith("工事の準備")


def test_added_field_appears_in_csv(setup, tmp_path, monkeypatch):
    """build_changes に項目を足すだけで、書き込まれて CSV に前と後の列ができる。"""
    salesforce = setup(_task("T1"))
    original = main_task_module.build_changes
    monkeypatch.setattr(
        run_module, "build_changes", lambda task: {**original(task), "Memo__c": "至急"}
    )

    main_module.main(["switch", "--execute"])

    assert salesforce.tasks[0]["Memo__c"] == "至急"
    (row,) = _read_csv(tmp_path / "output")
    assert row["後のMemo__c"] == "至急"
    assert "SELECT に無い" in row["前のMemo__c"]


def test_dry_run_only_writes_csv(setup, tmp_path):
    """dry-run ではタスクを変えず、ファイル名で dry-run と分かる CSV だけを書く。"""
    salesforce = setup(_task("T1"))

    assert main_module.main(["switch"]) == 0

    assert salesforce.tasks == [_task("T1")]
    assert _read_csv(tmp_path / "output")[0]["結果"] == Outcome.NOT_SENT
    assert [path.stem.endswith("_dry-run") for path in (tmp_path / "output").iterdir()] == [True]


@pytest.mark.parametrize("value", ["true", "false"])
def test_sandbox_comes_from_config(setup, value):
    salesforce = setup(replace={"SANDBOX = true": f"SANDBOX = {value}"})

    main_module.main(["switch", "--execute"])

    assert salesforce.sandbox is (value == "true")


def test_rejected_task_does_not_stop_others(setup, tmp_path):
    """断られたタスクがあっても残りは変え、終了コード 1 で終わる。"""
    salesforce = setup(_task("T1"), _task("T2"))
    salesforce.errors = {"T1": SalesforceRequestError("PATCH", "/x", 400, "変えられません")}

    assert main_module.main(["switch", "--execute"]) == 1

    rows = _read_csv(tmp_path / "output")
    assert [row["結果"] for row in rows] == [Outcome.REJECTED, Outcome.SUCCEEDED]
    assert rows[0]["理由"] == "変えられません"


@pytest.mark.parametrize(
    "error",
    [
        SalesforceError("Salesforce に接続できませんでした"),
        SalesforceRequestError("PATCH", "/x", 503, "混み合っています"),
        KeyboardInterrupt(),
    ],
)
def test_no_answer_stops_but_writes_csv(setup, tmp_path, error):
    """返事が無ければ止まるが、変えた・分からない・送っていないを CSV で見分けられる。"""
    salesforce = setup(_task("T1"), _task("T2"), _task("T3"))
    salesforce.errors = {"T2": error}

    with pytest.raises(type(error)):
        main_module.main(["switch", "--execute"])

    assert [row["結果"] for row in _read_csv(tmp_path / "output")] == [
        Outcome.SUCCEEDED,
        Outcome.UNKNOWN,
        Outcome.NOT_SENT,
    ]


def test_open_result_csv_stops_before_changing(setup, tmp_path):
    """その日の結果の CSV を Excel で開いていたら、タスクを変える前に止まる。

    変えた後に CSV を書けないと、元に戻すための前の値が残らないため。
    """
    salesforce = setup(_task("T1"))
    folder = tmp_path / "output"
    folder.mkdir()
    path = folder / f"本タスク切替結果_{today():%Y%m%d}.csv"
    path.write_text("前の回", encoding="utf-8")

    with opened_in_excel(path), pytest.raises(ComkenError, match="閉じて"):
        main_module.main(["switch", "--execute"])
    assert salesforce.tasks[0][Task2.SUBJECT] == _task("T1")[Task2.SUBJECT]
    assert path.read_text(encoding="utf-8") == "前の回"


def test_csv_failure_does_not_hide_first_error(setup, monkeypatch):
    """止まったときの CSV が書けなくても、止まった元のエラーが出る。"""
    salesforce = setup(_task("T1"))
    salesforce.errors = {"T1": SalesforceError("切れました")}

    def fail(*args: object) -> None:
        raise PermissionError("開いています")

    monkeypatch.setattr(run_module, "write_result_list", fail)

    with pytest.raises(SalesforceError, match="切れました"):
        main_module.main(["switch", "--execute"])


class TestReadFromExcel:
    """本番の API がまだ使えない間は、Excel から読み、変える中身は取り込み用の CSV に書く。"""

    def _setup_excel(self, setup, tmp_path, *tasks: dict[str, Any]) -> FakeSalesforce:
        book = openpyxl.Workbook()
        sheet = book.active
        sheet.append(list(tasks[0]))
        for task in tasks:
            sheet.append(list(task.values()))
        last_cell = f"{get_column_letter(len(tasks[0]))}{len(tasks) + 1}"
        sheet.add_table(Table(displayName="タスク", ref=f"A1:{last_cell}"))
        book.save(tmp_path / "salesforce.xlsx")
        return setup(replace={"READ_FROM_EXCEL = false": "READ_FROM_EXCEL = true"})

    def test_writes_import_csv_without_salesforce(self, setup, tmp_path):
        """対象の条件は API のときと同じ。日付は、日付のセルでも文字でも読む。"""
        date_cell = _task("T2") | {Task2.READY_DATE: dt.date(2026, 12, 6)}
        salesforce = self._setup_excel(
            setup,
            tmp_path,
            _task("T1", ready_date="2026/12/5"),
            date_cell,
            _task("T3", ready_date=""),
            _task("T4", subject="請求の確認"),
            _task("T5", subject=AFTER_SUBJECT),
            _task("T7", subject="◼︎先行アポ 日程調整依頼(STB)"),
            _task("T6") | {Task2.STATUS: "完了"},
            _task("T10") | {Task2.APPOINT_STATUS: "アポ済"},
            _task("T11") | {Task2.LINE_STATUS: "対象外"},
            _task("T8", created_days_ago=30),
            _task("T9", created_days_ago=31),
        )

        assert main_module.main(["switch", "--execute"]) == 0

        assert salesforce.sandbox is None  # Salesforce には繋がない
        rows = _read_csv(tmp_path / "output", "取り込む本タスク")
        assert [row["Id"] for row in rows] == ["T1", "T2", "T8"]
        assert rows[0][Task2.SUBJECT] == AFTER_SUBJECT
        assert set(rows[0]) == {
            "Id",
            Task2.SUBJECT,
            Task2.BODY,
            Task2.STATUS,
            Task2.PRIORITY,
        }
        assert ["2026/12/05" in rows[0][Task2.BODY], "2026/12/06" in rows[1][Task2.BODY]] == [
            True
        ] * 2
        result = _read_csv(tmp_path / "output")
        assert [row["結果"] for row in result] == [Outcome.NOT_SENT] * 3
        assert result[0]["前の件名"] == BEFORE_SUBJECT

    def test_missing_column_stops(self, setup, tmp_path):
        task = _task("T1")
        del task[Task2.BODY]
        self._setup_excel(setup, tmp_path, task)

        with pytest.raises(ComkenError, match=f"見出しがありません: {Task2.BODY}"):
            main_module.main(["switch", "--execute"])

    def test_bad_date_stops(self, setup, tmp_path):
        self._setup_excel(setup, tmp_path, _task("T1", ready_date="未定"))

        with pytest.raises(ComkenError, match="2 行目"):
            main_module.main(["switch", "--execute"])


@pytest.mark.parametrize("work", ["LINE", "TV"])
def test_subject_made_by_task_creation_is_switched(setup, work):
    """config.ini.example のとおりなら、タスク作成が作った件名は、そのまま切り替えの対象になる。"""
    setup()
    words = run_module.config.SUBJECT
    subjects = Subjects(words.SCHEDULE, {work: getattr(words, work)}, words.NEW)
    subject = subjects.new_subject(work)
    salesforce = setup(_task("T1", subject=subject))

    main_module.main(["switch", "--execute"])

    assert salesforce.tasks[0][Task2.SUBJECT] == subject.replace("先行アポ", "本アポ") != subject
