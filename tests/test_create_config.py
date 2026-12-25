"""config.ini の読み込み。dry-run・接続先・案件のクエリ名を読むところ。"""

from types import SimpleNamespace

import pytest
from comken.core.config import Config
from comken.core.table import Table
from comken.exceptions import ComkenError
from comken.runtime import dry_run, is_dry_run

import main as main_module
import src.create.run as run_module
from src.create.access import LINE_WORK, Job
from src.create.decide import Status
from src.create.result_list import Judgement, write_result_list
from src.result import Outcome
from tests.fakes import FakeAccess, FakeSalesforce, write_config


def _run_main(monkeypatch, config: Config) -> list[bool]:
    """main() を動かし、その中で dry-run が有効だったかを記録して返す。"""
    seen: list[bool] = []
    monkeypatch.setattr(main_module, "config", config)
    monkeypatch.setattr(main_module, "run_create", lambda: seen.append(is_dry_run()) or [])
    main_module.main(["create"])
    return seen


class TestDryRun:
    def test_dry_run_true_turns_dry_run_on(self, tmp_path, monkeypatch) -> None:
        assert _run_main(monkeypatch, write_config(tmp_path, dry_run="true")) == [True]

    def test_dry_run_false_turns_dry_run_off(self, tmp_path, monkeypatch) -> None:
        assert _run_main(monkeypatch, write_config(tmp_path, dry_run="false")) == [False]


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

    def test_receipt_query_is_read_from_config(self, tmp_path, monkeypatch) -> None:
        requested: list[str] = []

        class RecordingAccess(FakeAccess):
            def read_table(self, source: str) -> Table:
                requested.append(source)
                return super().read_table(source)

        monkeypatch.setattr(
            run_module, "config", write_config(tmp_path, receipt_query="Q_別のクエリ")
        )
        monkeypatch.setattr(run_module, "AccessDatabase", RecordingAccess)
        monkeypatch.setattr(
            run_module, "Solution", lambda **_: FakeSalesforce(tasks=[], contacts=[])
        )
        FakeAccess.reset(Table([], []))
        FakeAccess.tables["Q_別のクエリ"] = Table(["受付番号"], [])

        run_module.run()

        assert "Q_別のクエリ" in requested


@pytest.mark.parametrize("key", ["blocking", "blocking_body"])
def test_blocking_without_brackets_stops(tmp_path, monkeypatch, key) -> None:
    """[ ] を忘れると 1 文字ずつの一致になり、作るべきタスクを作らなくなるので止まる。"""
    monkeypatch.setattr(run_module, "config", write_config(tmp_path, **{key: "電話コンサル"}))

    with pytest.raises(ComkenError, match="BLOCKING"):
        run_module.run()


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
        path = write_result_list([Judgement(job, Status.TO_CREATE)], tmp_path)

    assert path is not None
    assert path.exists()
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
    def test_exit_code(self, tmp_path, monkeypatch, outcomes, expected) -> None:
        monkeypatch.setattr(main_module, "config", write_config(tmp_path))
        result = [SimpleNamespace(outcome=outcome) for outcome in outcomes]
        monkeypatch.setattr(main_module, "run_create", lambda: result)

        assert main_module.main(["create"]) == expected


@pytest.mark.parametrize("argv", [[], ["sync"], ["create", "switch"]])
def test_without_command_shows_usage(argv, monkeypatch) -> None:
    """引数が無い・違うときは、どちらも動かさず、終了コード 2 で終わる。"""

    def must_not_run() -> list:
        raise AssertionError("動かしてはいけない")

    monkeypatch.setattr(main_module, "run_create", must_not_run)
    monkeypatch.setattr(main_module, "run_switch", must_not_run)

    assert main_module.main(argv) == 2
