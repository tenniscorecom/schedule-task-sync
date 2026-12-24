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
# 下の 3 つは、マスタを引く列（工事委託会社 → TM_工事委託会社、施工担当班 → TM_作業会社、
# 管轄支店 → TM_所有者）
COL_CONTRACTOR = "工事委託会社"
COL_TEAM = "施工担当班"
COL_BRANCH = "管轄支店"
COL_REMOTE_STATION = "リモート局"
COL_TV_NEED = "光テレビ要否"


# ━━ マスタ ━━
class Master(NamedTuple):
    """マスタ 1 つ。``key`` 列の値から ``value`` 列の値を引く。"""

    table: str
    key: str
    value: str


LEAD_DAYS_MASTER = Master("TM_工事委託会社", key="工事委託会社", value="日数")
# 「有効」列は Access の Yes/No 型。True なら有効、False と空欄は無効（下の is_enabled）
ENABLED_MASTER = Master("TM_工事委託会社", key="工事委託会社", value="有効")
# 「作業会社」列には、案件の「施工担当班」と同じ値が入っている
WORK_COMPANY_MASTER = Master("TM_作業会社", key="作業会社", value="SalesforceID")
OWNER_MASTER = Master("TM_所有者", key="管轄支店", value="SalesforceID")
# 「施工班」列の値を、案件の「施工担当班」が空のときに使う
TEAM_MASTER = Master("TM_リモート局", key="リモート局", value="施工班")


@dataclass(frozen=True)
class Masters:
    """タスクを作るときに引くマスタ。キーは ``normalize`` した値。"""

    lead_days: dict[str, int]  # 工事委託会社 → アポまで空ける日数
    work_company_ids: dict[str, str]  # 作業会社（案件の施工担当班で引く）→ Salesforce の ID
    owner_ids: dict[str, str]  # 管轄支店 → 所有者（ユーザー）の Salesforce の ID
    team_by_remote_station: dict[str, str]  # リモート局 → 施工担当班（案件で空のときに補う）
    disabled_contractors: frozenset[str]  # 無効になっている工事委託会社


@dataclass(frozen=True)
class Job:
    """案件 1 件（回線工事か光テレビの 1 つ分）。"""

    receipt_no: str
    work_type: str  # LINE_WORK か TV_WORK
    customer_id: str
    contractor: str  # 工事委託会社
    team: str  # 施工担当班。作業会社を引く。クエリで空ならリモート局から補った値
    branch: str  # 管轄支店。所有者を引く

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
    def lookup(master: Master, *, use_first_row: bool = False) -> dict[str, object]:
        table = access.read_table(master.table)
        if use_first_row:
            table = _first_rows(table, master.key)
        pairs = table.lookup(master.key, master.value)
        return {key: value for key, value in pairs.items() if normalize(value)}

    # 作業会社のマスタだけは、同じ会社が何行もあることがあるので、最初の行を使う。
    # ほかのマスタは、同じキーが 2 行あれば止まる
    work_companies = lookup(WORK_COMPANY_MASTER, use_first_row=True)
    return Masters(
        lead_days={key: _lead_days(key, days) for key, days in lookup(LEAD_DAYS_MASTER).items()},
        work_company_ids={key: str(value) for key, value in work_companies.items()},
        owner_ids={key: str(value) for key, value in lookup(OWNER_MASTER).items()},
        team_by_remote_station={
            key: normalize(value) for key, value in lookup(TEAM_MASTER).items()
        },
        disabled_contractors=frozenset(
            key
            for key, value in access.read_table(ENABLED_MASTER.table)
            .lookup(ENABLED_MASTER.key, ENABLED_MASTER.value)
            .items()
            if not is_enabled(key, value)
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
        COL_TEAM,
        COL_BRANCH,
        COL_REMOTE_STATION,
        COL_TV_NEED,
    )

    # 同じ案件をまとめるための入れ物。キーは「同じ案件か」を見分ける項目
    jobs: dict[tuple[str, ...], Job] = {}
    for row in table:
        # 施工担当班が空なら、リモート局のマスタから補う
        team = normalize(row[COL_TEAM]) or masters.team_by_remote_station.get(
            normalize(row[COL_REMOTE_STATION]), ""
        )
        # 「要」のときだけ、光テレビの案件も作る
        needs_tv = normalize(row[COL_TV_NEED]) == TV_NEEDED
        for work_type in (LINE_WORK, TV_WORK) if needs_tv else (LINE_WORK,):
            # normalize で、全角・前後の空白・数値を同じ書き方にそろえる
            job = Job(
                receipt_no=normalize(row[COL_RECEIPT_NO]),
                work_type=work_type,
                customer_id=normalize(row[COL_CUSTOMER_ID]),
                contractor=normalize(row[COL_CONTRACTOR]),
                team=team,
                branch=normalize(row[COL_BRANCH]),
            )
            key = (job.receipt_no, job.work_type, job.customer_id)
            # パススルーの結合で同じ案件が何行も出ることがあるので、先の行だけを使う
            jobs.setdefault(key, job)
    logger.info("案件を読みました: %d 件（クエリは %d 行）", len(jobs), len(table))
    return list(jobs.values())
