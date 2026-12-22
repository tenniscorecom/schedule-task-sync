"""Access から案件とマスタを読む。

案件は Oracle へのパススルークエリで読む（Python から Oracle へ直接つなげないため、
Access を経由する）。
マスタは Access の中のテーブル。テーブル名・列名は、このファイルの先頭にある。
Access の場所と案件のクエリ名は ``config.ini`` にある。

案件の行を ``Job`` に整えるのは ``to_jobs``（読み先を知らない）。いずれ ODBC（pyodbc）で
Oracle から直接読むようにしても、``run.py`` で表を取る 1 行を変えるだけで済む。
"""

import logging
from dataclasses import dataclass
from typing import NamedTuple

from comken.core.table import Table
from comken.core.text import normalize
from comken.exceptions import ComkenError
from comken.toolbox.access import AccessDatabase

logger = logging.getLogger(__name__)

# ━━ 工事の種類と連携キー ━━
# 連携キー = 受付番号 10 桁 + 0 + 工事 1 桁（12 桁）

# 11 桁目。案件のクエリで新旧区分コードが 0 のものだけを抜いているので、0 で決まり
KEY_KIND_DIGIT = "0"
# 旧連携キー。連携キーを入れられなかった昔のタスクは、全部この値になっている
# （どの案件のものかは、タスクのカスタマーコードと件名で見分ける）
OLD_KEY = "999999999901"
# 12 桁目（3 は STB。このツールでは作らない）
LINE_WORK = "1"
TV_WORK = "2"
# 結果の CSV の「カテゴリー」列に出す名前
WORK_TYPE_NAMES = {LINE_WORK: "回線工事", TV_WORK: "光テレビ"}
# 回線工事は必ず要る。「光テレビ要否」がこの値のときだけ、光テレビも要る
TV_NEEDED = "要"

# ━━ 案件のパススルークエリの列 ━━
COL_RECEIPT_NO = "受付番号"
COL_CUSTOMER_ID = "お客様ID"
COL_CONTRACTOR = "工事委託会社"
COL_WORK_COMPANY = "作業会社"
COL_TEAM = "施工班"
COL_ROUTE = "ルート局"
COL_TV_NEED = "光テレビ要否"


# ━━ マスタ ━━
class Master(NamedTuple):
    """マスタ 1 つ。``key`` 列の値から ``value`` 列の値を引く。"""

    table: str
    key: str
    value: str


LEAD_DAYS_MASTER = Master("m_工事委託会社", key="工事委託会社", value="日数")
# 「有効」列は Access の Yes/No 型。True なら有効、False と空欄は無効（下の is_enabled）
ENABLED_MASTER = Master("m_工事委託会社", key="工事委託会社", value="有効")
WORK_COMPANY_MASTER = Master("m_作業会社", key="作業会社", value="SalesforceID")
OWNER_MASTER = Master("m_所有者", key="施工班", value="SalesforceID")
TEAM_MASTER = Master("m_ルート局", key="ルート局", value="施工班")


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
    work_type: str  # LINE_WORK か TV_WORK
    customer_id: str
    contractor: str  # 工事委託会社
    work_company: str  # 作業会社
    team: str  # 施工班。クエリで空ならルート局から補った値

    @property
    def link_key(self) -> str:
        """Salesforce の連携キー（12 桁。例: 0123456789 の回線工事なら 012345678901）。"""
        return f"{self.receipt_no}{KEY_KIND_DIGIT}{self.work_type}"

    @property
    def label(self) -> str:
        """ログに出す名前（例: 0123456789（回線工事））。"""
        return f"{self.receipt_no}（{self.work_type_name}）"

    @property
    def work_type_name(self) -> str:
        """回線工事か光テレビか。"""
        return WORK_TYPE_NAMES[self.work_type]


def read_masters(access: AccessDatabase) -> Masters:
    """Access のマスタを読む。"""

    # マスタの表を「キー → 値」の辞書にする（例: 作業会社の名前 → Salesforce の ID）。
    # 値が空の行は、マスタに無いのと同じにする（空の ID でタスクを作らず「マスタに無い」にする）
    def lookup(table: Table, master: Master) -> dict[str, object]:
        pairs = table.lookup(master.key, master.value)
        return {key: value for key, value in pairs.items() if normalize(value)}

    # 工事委託会社のマスタだけは、同じ会社が何行もあることがあるので、先の行だけを使う
    # （日数と有効は同じ行の値になる）。ほかのマスタは、同じキーが 2 行あれば止まる
    contractors = _first_rows(access.read_table(LEAD_DAYS_MASTER.table), LEAD_DAYS_MASTER.key)
    work_companies = lookup(access.read_table(WORK_COMPANY_MASTER.table), WORK_COMPANY_MASTER)
    owners = lookup(access.read_table(OWNER_MASTER.table), OWNER_MASTER)
    teams = lookup(access.read_table(TEAM_MASTER.table), TEAM_MASTER)
    enabled = contractors.lookup(ENABLED_MASTER.key, ENABLED_MASTER.value)
    return Masters(
        lead_days={
            key: _lead_days(key, days)
            for key, days in lookup(contractors, LEAD_DAYS_MASTER).items()
        },
        work_company_ids={key: str(value) for key, value in work_companies.items()},
        owner_ids={key: str(value) for key, value in owners.items()},
        team_by_route={key: normalize(value) for key, value in teams.items()},
        disabled_contractors=frozenset(
            key for key, value in enabled.items() if not is_enabled(key, value)
        ),
    )


def _first_rows(table: Table, key: str) -> Table:
    """``key`` 列の値が同じ行のうち、最初の 1 行だけを残した表。"""
    rows: dict[str, dict[str, object]] = {}
    for value, row in zip(table.column(key), table, strict=True):
        # 全角・前後の空白だけが違う名前も、同じ会社とみなす
        rows.setdefault(normalize(value), row)
    return Table(table.columns, list(rows.values()))


def _lead_days(contractor: str, value: object) -> int:
    """工事委託会社の「日数」を数にする。

    数でない値（「15日」「未定」）ではアポの日付を計算できない。どの会社のどの値が
    悪いのかを示して止められるよう、Access の設定の直し方まで書く。
    """
    try:
        return int(normalize(value))
    except ValueError:
        raise ComkenError(
            f"{LEAD_DAYS_MASTER.table} の「{LEAD_DAYS_MASTER.value}」が数ではありません"
            f"（工事委託会社「{contractor}」の値: {value!r}）。\n"
            f"対処: Access の {LEAD_DAYS_MASTER.table} の"
            f"「{LEAD_DAYS_MASTER.value}」列を数にしてください。"
        ) from None


def is_enabled(contractor: str, value: object) -> bool:
    """工事委託会社のマスタの「有効」列（Yes/No 型）の値を、True / False のまま判定する。

    normalize で文字にすると、True が "True" という文字になり、どの文字なら有効かを
    別に決めておく必要が出る。Yes/No 型は True / False で読めるので、そのまま使う。
    空欄（None か空文字。表に読むと空文字になることがある）は無効とみなす。
    Yes/No 型でない値（文字・数値）が来たら、列の型が
    違うので止まる（勝手に有効・無効を決めると、作るべきタスクを作らないことがある）。
    """
    if value is None or value == "":
        return False
    if isinstance(value, bool):
        return value
    raise ComkenError(
        f"{ENABLED_MASTER.table} の「{ENABLED_MASTER.value}」列が Yes/No 型ではありません"
        f"（工事委託会社「{contractor}」の値: {value!r}）。\n"
        f"対処: Access で「{ENABLED_MASTER.value}」列のデータ型を Yes/No 型にしてください。"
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
                work_type=work_type,
                customer_id=normalize(row[COL_CUSTOMER_ID]),
                contractor=normalize(row[COL_CONTRACTOR]),
                work_company=normalize(row[COL_WORK_COMPANY]),
                team=team,
            )
            key = (job.receipt_no, job.work_type, job.customer_id)
            # パススルーの結合で同じ案件が何行も出ることがあるので、先の行だけを使う
            jobs.setdefault(key, job)
    logger.info("案件を読みました: %d 件（クエリは %d 行）", len(jobs), len(table))
    return list(jobs.values())
