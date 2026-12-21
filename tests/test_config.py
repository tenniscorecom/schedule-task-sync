"""config.ini の読み込み。dry-run・接続先・案件のクエリ名を読むところ。"""

import pytest
from comken.core.config import Config
from comken.core.table import Table
from comken.exceptions import ComkenError
from comken.runtime import dry_run, is_dry_run

import main as main_module
import src.run as run_module
from src.access import Job
from src.constants import LINE_WORK
from src.decide import Status
from src.result_list import Judgement, write_result_list
from tests.fakes import FakeAccess, FakeSalesforce, write_config


def _run_main(monkeypatch, config: Config) -> list[bool]:
    """main() を動かし、その中で dry-run が有効だったかを記録して返す。"""
    seen: list[bool] = []
    monkeypatch.setattr(main_module, "config", config)
    monkeypatch.setattr(main_module, "run", lambda: seen.append(is_dry_run()))
    main_module.main()
    return seen


class TestDryRun:
    def test_dry_run_true_turns_dry_run_on(self, tmp_path, monkeypatch) -> None:
        assert _run_main(monkeypatch, write_config(tmp_path, dry_run="true")) == [True]

    def test_dry_run_false_turns_dry_run_off(self, tmp_path, monkeypatch) -> None:
        assert _run_main(monkeypatch, write_config(tmp_path, dry_run="false")) == [False]

    def test_dry_run_must_be_true_or_false(self, tmp_path, monkeypatch) -> None:
        """「はい」のように書くと真とみなして、本番に書いてしまう。"""
        monkeypatch.setattr(main_module, "config", write_config(tmp_path, dry_run="はい"))

        with pytest.raises(ComkenError, match="true か false"):
            main_module.main()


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
        monkeypatch.setattr(run_module, "OUTPUT_FOLDER", tmp_path / "out")
        FakeAccess.reset(Table([], []))

        run_module.run()

        assert received == {"sandbox": value == "true"}

    @pytest.mark.parametrize(
        ("dry_run_on", "sandbox", "expected"),
        [
            (True, "true", "dry-run（タスクは作らない）／接続先は Solution のサンドボックス"),
            (False, "false", "書き込み（タスクを作る）／接続先は Solution の本番"),
        ],
    )
    def test_run_mode_is_logged_first(
        self, tmp_path, monkeypatch, caplog, dry_run_on, sandbox, expected
    ) -> None:
        """ログの最初の行で、dry-run か・どこに繋いだかが分かる。"""
        monkeypatch.setattr(run_module, "config", write_config(tmp_path, sandbox=sandbox))
        monkeypatch.setattr(
            run_module, "Solution", lambda **_: FakeSalesforce(tasks=[], contacts=[])
        )
        monkeypatch.setattr(run_module, "AccessDatabase", FakeAccess)
        monkeypatch.setattr(run_module, "OUTPUT_FOLDER", tmp_path / "out")
        FakeAccess.reset(Table([], []))

        with caplog.at_level("INFO"), dry_run(dry_run_on):
            run_module.run()

        assert caplog.records[0].getMessage() == f"動かし方: {expected}"

    def test_sandbox_must_be_true_or_false(self, tmp_path, monkeypatch) -> None:
        """「ture」のように書くと本番の組織につながってしまう。"""
        monkeypatch.setattr(run_module, "config", write_config(tmp_path, sandbox="ture"))

        with pytest.raises(ComkenError, match="true か false"):
            run_module.run()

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
        monkeypatch.setattr(run_module, "OUTPUT_FOLDER", tmp_path / "out")
        FakeAccess.reset(Table([], []))
        FakeAccess.tables["Q_別のクエリ"] = Table(["受付番号"], [])

        run_module.run()

        assert "Q_別のクエリ" in requested


@pytest.mark.parametrize("dry_run_on", [True, False])
def test_result_file_name_shows_dry_run(tmp_path, dry_run_on) -> None:
    """dry-run の結果の CSV は、ファイル名だけで本番の結果と見分けられる。"""
    job = Job(
        receipt_no="0123456789",
        receipt_kind="回線新規契約",
        work_type=LINE_WORK,
        old_new="1",
        customer_id="C1",
        contractor="委託A",
        work_company="作業A",
        team="班A",
    )
    with dry_run(dry_run_on):
        path = write_result_list([Judgement(job, Status.TO_CREATE)], tmp_path)

    assert path is not None
    assert path.exists()
    assert path.name.endswith("_dry-run.csv") == dry_run_on
