"""Access から案件とマスタを読む。

案件は Oracle へのパススルークエリで読む（Python から Oracle へ直接つなげないため、
Access を経由する）。
マスタは Access の中のテーブル。テーブル名・列名は ``src/constants.py`` にある。
案件のクエリ名は ``config.ini`` にある。

案件の行を ``Job`` に整えるのは ``to_jobs``（読み先を知らない）。いずれ ODBC（pyodbc）で
Oracle から直接読むようにしても、``run.py`` で表を取る 1 行を変えるだけで済む。
"""

import logging
from dataclasses import dataclass

from comken.core.table import Table
from comken.core.text import normalize
from comken.toolbox.access import AccessDatabase

from src.constants import (
    COL_CONTRACTOR,
    COL_CUSTOMER_ID,
    COL_OLD_NEW,
    COL_RECEIPT_KIND,
    COL_RECEIPT_NO,
    COL_ROUTE,
    COL_TEAM,
    COL_TV_NEED,
    COL_WORK_COMPANY,
    ENABLED_MASTER,
    ENABLED_VALUES,
    LEAD_DAYS_MASTER,
    LINE_WORK,
    OWNER_MASTER,
    RECEIPT_KIND_DIGITS,
    TEAM_MASTER,
    TV_NEEDED,
    TV_WORK,
    WORK_COMPANY_MASTER,
    WORK_TYPE_NAMES,
    Master,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Masters:
    """タスクを作るときに引くマスタ。キーは ``normalize`` した値。"""

    lead_days: dict[str, int]  # 工事委託会社 → アポまで空ける日数
    work_company_ids: dict[str, str]  # 作業会社 → Salesforce の ID
    owner_ids: dict[str, str]  # 施工班 → 所有者（ユーザー）の Salesforce の ID
    team_by_route: dict[str, str]  # ルート局 → 施工班（案件に施工班が無いときに補う）
    disabled_contractors: frozenset[str]  # 無効になっている工事委託会社


@dataclass(frozen=True)
class Job:
    """案件 1 件（回線工事か光テレビの 1 つ分）。"""

    receipt_no: str
    receipt_kind: str  # 受付区分の文言
    work_type: str  # LINE_WORK か TV_WORK
    old_new: str  # 新旧区分コード
    customer_id: str
    contractor: str  # 工事委託会社
    work_company: str  # 作業会社
    team: str  # 施工班。クエリで空ならルート局から補った値

    @property
    def link_key(self) -> str:
        """Salesforce の連携キー（12 桁）。受付区分の番号が分からなければ空文字。"""
        kind_digit = receipt_kind_digit(self.receipt_kind)
        return f"{self.receipt_no}{kind_digit}{self.work_type}" if kind_digit else ""

    @property
    def label(self) -> str:
        """ログに出す名前（例: 0123456789（回線工事））。"""
        return f"{self.receipt_no}（{self.work_type_name}）"

    @property
    def work_type_name(self) -> str:
        """回線工事か光テレビか。"""
        return WORK_TYPE_NAMES[self.work_type]


def receipt_kind_digit(receipt_kind: str) -> str:
    """連携キーの 11 桁目を、受付区分の文言から決める。知らない文言なら空文字。

    0 と決めつけると、違う連携キーのタスクを作ってしまうので、知らない文言は作らずに知らせる。
    """
    return RECEIPT_KIND_DIGITS.get(receipt_kind, "")


def read_masters(access: AccessDatabase) -> Masters:
    """Access のマスタを読む。"""

    # マスタの表を「キー → 値」の辞書にする（例: 作業会社の名前 → Salesforce の ID）
    def lookup(master: Master) -> dict[str, object]:
        return access.read_table(master.table).lookup(master.key, master.value)

    return Masters(
        lead_days={key: int(normalize(days)) for key, days in lookup(LEAD_DAYS_MASTER).items()},
        work_company_ids={key: str(value) for key, value in lookup(WORK_COMPANY_MASTER).items()},
        owner_ids={key: str(value) for key, value in lookup(OWNER_MASTER).items()},
        team_by_route={key: normalize(value) for key, value in lookup(TEAM_MASTER).items()},
        # 「有効」と読める値以外は、空欄も含めて全部無効とみなす
        disabled_contractors=frozenset(
            key
            for key, value in lookup(ENABLED_MASTER).items()
            if normalize(value) not in ENABLED_VALUES
        ),
    )


def to_jobs(table: Table, masters: Masters) -> list[Job]:
    """パススルークエリの表を案件にする。

    1 行から回線工事の 1 件を作り、光テレビが要る行は光テレビの 1 件も作る。
    同じ案件の行は 1 件にまとめる。
    """
    if len(table) == 0:
        # 0 件のときは Access から列名が取れないので、列の確認はしない
        return []
    # 列が足りなければ、ある列の一覧を付けて止まる
    table = table.select(
        COL_RECEIPT_NO,
        COL_CUSTOMER_ID,
        COL_CONTRACTOR,
        COL_WORK_COMPANY,
        COL_TEAM,
        COL_ROUTE,
        COL_OLD_NEW,
        COL_RECEIPT_KIND,
        COL_TV_NEED,
    )

    # 同じ案件をまとめるための入れ物。キーは「同じ案件か」を見分ける項目
    jobs: dict[tuple[str, ...], Job] = {}
    for row in table:
        # 施工班が空なら、ルート局のマスタから補う
        team = normalize(row[COL_TEAM]) or masters.team_by_route.get(normalize(row[COL_ROUTE]), "")
        # 「要」のときだけ、光テレビの案件も作る
        needs_tv = normalize(row[COL_TV_NEED]) == TV_NEEDED
        for work_type in (LINE_WORK, TV_WORK) if needs_tv else (LINE_WORK,):
            # normalize で、全角・前後の空白・数値を同じ書き方にそろえる
            job = Job(
                receipt_no=normalize(row[COL_RECEIPT_NO]),
                receipt_kind=normalize(row[COL_RECEIPT_KIND]),
                work_type=work_type,
                old_new=normalize(row[COL_OLD_NEW]),
                customer_id=normalize(row[COL_CUSTOMER_ID]),
                contractor=normalize(row[COL_CONTRACTOR]),
                work_company=normalize(row[COL_WORK_COMPANY]),
                team=team,
            )
            key = (
                job.receipt_no,
                job.receipt_kind,
                job.work_type,
                job.old_new,
                job.customer_id,
            )
            # パススルーの結合で同じ案件が何行も出ることがあるので、先の行だけを使う
            jobs.setdefault(key, job)
    logger.info("案件を読みました: %d 件（クエリは %d 行）", len(jobs), len(table))
    return list(jobs.values())
