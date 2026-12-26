"""入口（main.py）の引数と、config.ini の読み込み。dry-run・接続先・案件のクエリ名を読むところ。"""

import importlib
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from comken import comken_logger
from comken.core.table import Table
from comken.exceptions import ComkenError
from comken.runtime import dry_run, is_debug, is_dry_run

import main as main_module
import src.create.run as run_module
from src.create.access import LINE_WORK, Job
from src.create.decide import Status
from src.create.result_list import RESULT_NAME, Judgement
from src.result import Outcome, report
from tests.fakes import FakeAccess, FakeSalesforce, write_config


@pytest.mark.parametrize("command", ["create", "switch"])
def test_main_py_runs_in_dry_run_without_debug(monkeypatch, command) -> None:
    """公開しているこの main.py は、そのまま動かすと dry-run で、DEBUG のログは出さない。

    本番にするのは社内のコピーで dry_run(False) にしたときだけ（引数では選ばない）。
    """
    seen: list[tuple[bool, bool]] = []
    module = importlib.import_module(f"src.{command}.run")
    monkeypatch.setattr(module, "run", lambda: seen.append((is_dry_run(), is_debug())) or [])
    # ログの準備はテストでは要らない（logs フォルダに書かない）
    monkeypatch.setattr(comken_logger, "setup_local_logging", lambda: None)
    monkeypatch.setattr(sys, "argv", ["main.py", command])

    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(Path(main_module.__file__)), run_name="__main__")

    assert (stopped.value.code, seen) == (0, [(True, False)])


class TestRunSettings:
    @pytest.mark.parametrize("value", ["true", "false"])
    def test_sandbox_from_config_is_passed_to_solution(self, tmp_path, monkeypatch, value) -> None:
        received: dict[str, object] = {}

        def fake_solution(**kwargs: object) -> FakeSalesforce:
            received.update(kwargs)
            return FakeSalesforce(tasks=[], contacts=[])

        monkeypatch.setattr(run_module, "config", write_config(tmp_path, sandbox=value))
        monkeypatch.setattr(run_module, "Solution", fake_solution)
        monkeypatch.setattr(run_module, "AccessDatabase", FakeAccess)
        FakeAccess.reset(Table([], []))

        run_module.run()

        assert received == {"sandbox": value == "true"}

    def test_job_query_is_read_from_config(self, tmp_path, monkeypatch) -> None:
        requested: list[str] = []

        class RecordingAccess(FakeAccess):
            def read_table(self, source: str) -> Table:
                requested.append(source)
                return super().read_table(source)

        monkeypatch.setattr(run_module, "config", write_config(tmp_path, job_query="Q_別のクエリ"))
        monkeypatch.setattr(run_module, "AccessDatabase", RecordingAccess)
        monkeypatch.setattr(
            run_module, "Solution", lambda **_: FakeSalesforce(tasks=[], contacts=[])
        )
        FakeAccess.reset(Table([], []))
        FakeAccess.tables["Q_別のクエリ"] = Table(["受付番号"], [])

        run_module.run()

        assert "Q_別のクエリ" in requested


@pytest.mark.parametrize("dry_run_on", [True, False])
def test_result_file_name_shows_dry_run(tmp_path, dry_run_on) -> None:
    """dry-run の結果の CSV は、ファイル名だけで本番の結果と見分けられる。"""
    job = Job(
        receipt_no="0123456789",
        work_type=LINE_WORK,
        customer_id="C1",
        contractor="委託A",
        team="班A",
        branch="支店A",
    )
    with dry_run(dry_run_on):
        report([Judgement(job, Status.TO_CREATE)], [], tmp_path, RESULT_NAME)

    (path,) = tmp_path.iterdir()
    assert path.name.endswith("_dry-run.csv") == dry_run_on


class TestExitCode:
    """断られたタスクが 1 件でもあれば、終了コード 1（RPA が成功と見分けられるように）。"""

    @pytest.mark.parametrize(
        ("outcomes", "expected"),
        [
            ([Outcome.SUCCEEDED, Outcome.REJECTED], 1),
            ([Outcome.SUCCEEDED, Outcome.NOT_NEEDED, Outcome.NEEDS_CHECK], 0),
            ([], 0),
        ],
    )
    def test_exit_code(self, monkeypatch, outcomes, expected) -> None:
        result = [SimpleNamespace(outcome=outcome) for outcome in outcomes]
        monkeypatch.setattr(main_module, "run_create", lambda: result)

        assert main_module.main(["create"]) == expected


def test_time_is_logged_even_when_stopped(monkeypatch, caplog) -> None:
    """始めたことと、かかった時間は、途中で止まったときもログに出る。"""

    def stop() -> list:
        raise ComkenError("止まった")

    monkeypatch.setattr(main_module, "run_create", stop)
    with caplog.at_level("INFO"), pytest.raises(ComkenError):
        main_module.main(["create"])

    assert "タスク作成を始めます" in caplog.text
    assert "タスク作成にかかった時間: " in caplog.text


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["sync"],
        ["create", "switch"],
        ["create", "--exec"],
        ["--execute"],
        # 前の起動の引数を付けたままの呼び出しも止める（dry-run は main.py で決めるので）
        ["create", "--execute"],
        ["switch", "--debug"],
    ],
)
def test_without_command_shows_usage(argv, monkeypatch) -> None:
    """引数が無い・違うときは、どちらも動かさず、終了コード 2 で終わる。"""

    def must_not_run() -> list:
        raise AssertionError("動かしてはいけない")

    monkeypatch.setattr(main_module, "run_create", must_not_run)
    monkeypatch.setattr(main_module, "run_switch", must_not_run)

    assert main_module.main(argv) == 2
