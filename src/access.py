"""Access から受付とマスタを読む。

受付は Oracle へのパススルークエリ（Python から Oracle へ直接つなげないため、Access を経由する）。
マスタは Access の中のテーブル。どちらも名前は仮なので、社内で直す。
"""

import datetime as dt
from dataclasses import dataclass
from typing import NamedTuple

from comken.core.dates import parse_cell_date
from comken.core.text import normalize
from comken.toolbox.access import AccessDatabase

# ── 受付（パススルークエリ）── TODO: 実際のクエリ名・列名に直す
RECEIPT_QUERY = "Q_受付"
COL_RECEIPT_NO = "受付番号"
COL_CUSTOMER_ID = "お客様ID"
COL_CONTRACTOR = "工事委託会社"
COL_WORK_COMPANY = "作業会社"
COL_TEAM = "施工班"
COL_ROUTE = "ルート局"
COL_BASE_DATE = "基準日"  # アポを取れる日を数え始める日


class Master(NamedTuple):
    """Access のマスタ 1 つ。``key`` 列の値から ``value`` 列の値を引く。"""

    table: str
    key: str
    value: str


# ── マスタ ── TODO: 実際のテーブル名・列名に直す
LEAD_DAYS_MASTER = Master("m_工事委託会社", "工事委託会社", "日数")
WORK_COMPANY_MASTER = Master("m_作業会社", "作業会社", "SalesforceID")
OWNER_MASTER = Master("m_所有者", "施工班", "SalesforceID")
TEAM_MASTER = Master("m_ルート局", "ルート局", "施工班")


@dataclass(frozen=True)
class Masters:
    """タスクを作るときに引くマスタ。キーは ``normalize`` した値。"""

    lead_days: dict[str, int]  # 工事委託会社 → アポまで空ける日数
    work_company_ids: dict[str, str]  # 作業会社 → Salesforce の ID
    owner_ids: dict[str, str]  # 施工班 → 所有者（ユーザー）の Salesforce の ID
    team_by_route: dict[str, str]  # ルート局 → 施工班（受付に施工班が無いときに補う）


@dataclass(frozen=True)
class Receipt:
    """受付 1 件。"""

    receipt_no: str
    customer_id: str
    contractor: str  # 工事委託会社
    work_company: str  # 作業会社
    team: str  # 施工班。受付で空ならルート局から補った値
    base_date: dt.date | None  # アポを取れる日を数え始める日


def read_masters(access: AccessDatabase) -> Masters:
    """Access のマスタを読む。"""

    def lookup(master: Master) -> dict[str, object]:
        return access.read_table(master.table).lookup(master.key, master.value)

    return Masters(
        lead_days={key: int(normalize(days)) for key, days in lookup(LEAD_DAYS_MASTER).items()},
        work_company_ids={key: str(value) for key, value in lookup(WORK_COMPANY_MASTER).items()},
        owner_ids={key: str(value) for key, value in lookup(OWNER_MASTER).items()},
        team_by_route={key: normalize(value) for key, value in lookup(TEAM_MASTER).items()},
    )


def read_receipts(access: AccessDatabase, masters: Masters) -> list[Receipt]:
    """パススルークエリから受付を読む。同じ受付番号は 1 件にまとめる。"""
    table = access.read_table(RECEIPT_QUERY)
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
        COL_BASE_DATE,
    )

    receipts: dict[str, Receipt] = {}
    for row in table:
        receipt_no = normalize(row[COL_RECEIPT_NO])
        if receipt_no in receipts:
            continue  # パススルーの結合で同じ受付が何行も出ることがある
        team = normalize(row[COL_TEAM]) or masters.team_by_route.get(normalize(row[COL_ROUTE]), "")
        receipts[receipt_no] = Receipt(
            receipt_no=receipt_no,
            customer_id=normalize(row[COL_CUSTOMER_ID]),
            contractor=normalize(row[COL_CONTRACTOR]),
            work_company=normalize(row[COL_WORK_COMPANY]),
            team=team,
            base_date=parse_cell_date(row[COL_BASE_DATE]),
        )
    return list(receipts.values())
