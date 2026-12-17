"""Access から案件とマスタを読む。

案件は Oracle へのパススルークエリで読む（Python から Oracle へ直接つなげないため、
Access を経由する）。
マスタは Access の中のテーブル。どちらも名前は仮なので、社内で直す。

案件の行を ``Job`` に整えるのは ``to_jobs``（読み先を知らない）。いずれ ODBC（pyodbc）で
Oracle から直接読むようにしても、``run.py`` で表を取る 1 行を変えるだけで済む。
"""

import logging
from dataclasses import dataclass
from typing import NamedTuple

from comken.core.table import Table
from comken.core.text import normalize
from comken.toolbox.access import AccessDatabase

logger = logging.getLogger(__name__)

# ── 案件（パススルークエリ）── TODO: 実際のクエリ名・列名に直す
RECEIPT_QUERY = "Q_受付"
COL_RECEIPT_NO = "受付番号"
COL_CUSTOMER_ID = "お客様ID"
COL_CONTRACTOR = "工事委託会社"
COL_WORK_COMPANY = "作業会社"
COL_TEAM = "施工班"
COL_ROUTE = "ルート局"
COL_OLD_NEW = "新旧区分コード"
COL_RECEIPT_KIND = "受付区分"
COL_TV_NEED = "光テレビ要否"

# 連携キーの 11 桁目。受付区分の文言 → 番号。文言が増えたらここに足す
# TODO: 実際の文言に直す
RECEIPT_KIND_DIGITS = {"回線新規契約": "0"}
# 連携キーの 12 桁目（3 は STB。このツールでは作らない）
LINE_WORK = "1"
TV_WORK = "2"
WORK_TYPE_NAMES = {LINE_WORK: "回線工事", TV_WORK: "光テレビ"}
# 回線工事は必ず要る。光テレビ要否がこの値のときだけ、光テレビも要る（ふつうは「否」か空欄）
TV_NEEDED = "要"


class Master(NamedTuple):
    """Access のマスタ 1 つ。``key`` 列の値から ``value`` 列の値を引く。"""

    table: str
    key: str
    value: str


# ── マスタ ── TODO: 実際のテーブル名・列名に直す
LEAD_DAYS_MASTER = Master("m_工事委託会社", "工事委託会社", "日数")
WORK_COMPANY_MASTER = Master("m_作業会社", "作業会社", "SalesforceID")
ENABLED_MASTER = Master("m_工事委託会社", "工事委託会社", "有効")
OWNER_MASTER = Master("m_所有者", "施工班", "SalesforceID")
TEAM_MASTER = Master("m_ルート局", "ルート局", "施工班")
# 「有効」列がこのどれかなら有効（Access の Yes/No 型は True か -1 で読める）。空欄は無効
ENABLED_VALUES = frozenset({"True", "-1", "1", "有効"})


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

    def lookup(master: Master) -> dict[str, object]:
        return access.read_table(master.table).lookup(master.key, master.value)

    return Masters(
        lead_days={key: int(normalize(days)) for key, days in lookup(LEAD_DAYS_MASTER).items()},
        work_company_ids={key: str(value) for key, value in lookup(WORK_COMPANY_MASTER).items()},
        owner_ids={key: str(value) for key, value in lookup(OWNER_MASTER).items()},
        team_by_route={key: normalize(value) for key, value in lookup(TEAM_MASTER).items()},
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

    jobs: dict[tuple[str, ...], Job] = {}
    for row in table:
        team = normalize(row[COL_TEAM]) or masters.team_by_route.get(normalize(row[COL_ROUTE]), "")
        needs_tv = normalize(row[COL_TV_NEED]) == TV_NEEDED
        for work_type in (LINE_WORK, TV_WORK) if needs_tv else (LINE_WORK,):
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
