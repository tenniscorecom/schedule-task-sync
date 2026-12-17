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
COL_WORK_TYPE = "工事区分"
COL_OLD_NEW = "新旧区分コード"

# 工事区分 → 名前。連携キーの 12 桁目になる
WORK_TYPES = {"1": "回線工事", "2": "光テレビ", "3": "STB"}
# 連携キーの 11 桁目（受付区分: 回線の新規申し込みかどうか）。
# パススルークエリで受付区分が 0 の行だけを取るので、いつも 0
RECEIPT_KIND = "0"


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
    """案件 1 件（工事区分ごと。同じ受付番号でも回線工事と光テレビは別の案件として扱う）。"""

    receipt_no: str
    work_type: str  # 工事区分（WORK_TYPES のキー。それ以外の値もありうる）
    old_new: str  # 新旧区分コード
    customer_id: str
    contractor: str  # 工事委託会社
    work_company: str  # 作業会社
    team: str  # 施工班。クエリで空ならルート局から補った値

    @property
    def link_key(self) -> str:
        """Salesforce の連携キー（受付番号 10 桁 + 受付区分 + 工事区分）。"""
        return f"{self.receipt_no}{RECEIPT_KIND}{self.work_type}"

    @property
    def label(self) -> str:
        """ログに出す名前（例: 0123456789（回線工事））。"""
        return f"{self.receipt_no}（{self.work_type_name}）"

    @property
    def work_type_name(self) -> str:
        """工事区分の名前。知らない区分は、値のまま返す。"""
        return WORK_TYPES.get(self.work_type, self.work_type)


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

    対象外の案件もここでは捨てない（作らなかった理由を結果のリストに出すため）。
    キー（受付番号・工事区分・お客様ID・新旧区分コード）が全部同じ行は 1 件にまとめる。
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
        COL_WORK_TYPE,
        COL_OLD_NEW,
    )

    jobs: dict[tuple[str, str, str, str], Job] = {}
    for row in table:
        team = normalize(row[COL_TEAM]) or masters.team_by_route.get(normalize(row[COL_ROUTE]), "")
        job = Job(
            receipt_no=normalize(row[COL_RECEIPT_NO]),
            work_type=normalize(row[COL_WORK_TYPE]),
            old_new=normalize(row[COL_OLD_NEW]),
            customer_id=normalize(row[COL_CUSTOMER_ID]),
            contractor=normalize(row[COL_CONTRACTOR]),
            work_company=normalize(row[COL_WORK_COMPANY]),
            team=team,
        )
        # パススルーの結合で同じ案件が何行も出ることがあるので、先の行だけを使う
        jobs.setdefault((job.receipt_no, job.work_type, job.customer_id, job.old_new), job)
    logger.info("案件を読みました: %d 件（クエリは %d 行）", len(jobs), len(table))
    return list(jobs.values())
