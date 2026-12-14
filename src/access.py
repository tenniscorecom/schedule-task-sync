"""Access から受付とマスタを読む。

受付は Oracle へのパススルークエリ（Python から Oracle へ直接つなげないため、Access を経由する）。
マスタは Access の中のテーブル。どちらも名前は仮なので、社内で直す。

受付の行を ``Receipt`` に整えるのは ``to_receipts``（読み先を知らない）。いずれ ODBC（pyodbc）で
Oracle から直接読むようにしても、``run.py`` で表を取る 1 行を変えるだけで済む。
"""

import logging
from dataclasses import dataclass
from typing import NamedTuple

from comken.core.table import Table
from comken.core.text import normalize
from comken.toolbox.access import AccessDatabase

logger = logging.getLogger(__name__)

# ── 受付（パススルークエリ）── TODO: 実際のクエリ名・列名に直す
RECEIPT_QUERY = "Q_受付"
COL_RECEIPT_NO = "受付番号"
COL_CUSTOMER_ID = "お客様ID"
COL_CONTRACTOR = "工事委託会社"
COL_WORK_COMPANY = "作業会社"
COL_TEAM = "施工班"
COL_ROUTE = "ルート局"
COL_WORK_TYPE = "工事区分"

# 工事区分 → 名前。連携キーの 12 桁目になる。STB（3）は対象外なので読まない
WORK_TYPES = {"1": "回線工事", "2": "光テレビ"}
# 連携キーの 11 桁目（受付区分: 回線の新規申し込みかどうか）。
# パススルークエリで 0 の受付だけを取るので、いつも 0
RECEIPT_KIND = "0"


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
    """受付 1 件（工事区分ごと。同じ受付番号でも回線工事と光テレビは別の受付として扱う）。"""

    receipt_no: str
    work_type: str  # 工事区分（WORK_TYPES のキー）
    customer_id: str
    contractor: str  # 工事委託会社
    work_company: str  # 作業会社
    team: str  # 施工班。受付で空ならルート局から補った値

    @property
    def link_key(self) -> str:
        """Salesforce の連携キー（受付番号 10 桁 + 受付区分 + 工事区分）。"""
        return f"{self.receipt_no}{RECEIPT_KIND}{self.work_type}"

    @property
    def label(self) -> str:
        """ログと CSV に出す名前（例: 0123456789（回線工事））。"""
        return f"{self.receipt_no}（{WORK_TYPES[self.work_type]}）"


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


def is_target(receipt: Receipt) -> bool:
    """Python 側で絞り込む条件（パススルークエリで絞りきれないもの）。

    TODO: 条件があれば社内で書く。今は全部を対象にする。
    """
    return True


def to_receipts(table: Table, masters: Masters) -> list[Receipt]:
    """パススルークエリの表を受付にする。

    対象外の工事区分（STB など）と ``is_target`` に当たらない受付は除く。
    同じ受付番号・工事区分は 1 件にまとめる。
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
    )

    receipts: dict[tuple[str, str], Receipt] = {}
    other_work_types = 0
    for row in table:
        receipt_no = normalize(row[COL_RECEIPT_NO])
        work_type = normalize(row[COL_WORK_TYPE])
        if work_type not in WORK_TYPES:
            other_work_types += 1
            continue
        if (receipt_no, work_type) in receipts:
            continue  # パススルーの結合で同じ受付が何行も出ることがある
        team = normalize(row[COL_TEAM]) or masters.team_by_route.get(normalize(row[COL_ROUTE]), "")
        receipts[receipt_no, work_type] = Receipt(
            receipt_no=receipt_no,
            work_type=work_type,
            customer_id=normalize(row[COL_CUSTOMER_ID]),
            contractor=normalize(row[COL_CONTRACTOR]),
            work_company=normalize(row[COL_WORK_COMPANY]),
            team=team,
        )
    targets = [receipt for receipt in receipts.values() if is_target(receipt)]
    logger.info(
        "受付を読みました: %d 件（対象外の工事区分 %d 行、絞り込みで除いた %d 件）",
        len(targets),
        other_work_types,
        len(receipts) - len(targets),
    )
    return targets
