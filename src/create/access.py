"""Access から案件を読む。

案件は Access の選択クエリ（``config.ini`` の [ACCESS] JOB_QUERY）で 1 回だけ読む。そのクエリが、
Oracle へのパススルークエリ（OAuthシステムの案件）にマスタ（TM_ で始まるテーブル）を結合し、
施工担当班が空ならリモート局の施工班で補った形で返す。Python はマスタを読まず、値を補いもしない
（クエリの SQL は docs/仕様書.md の「Access のクエリ」）。

案件の行を ``Job`` に整えるのは ``to_jobs``（読み先を知らない）。いずれ ODBC（pyodbc）で
Oracle から直接読むようにしても、``run.py`` で表を取る 1 行を変えるだけで済む。
"""

import logging
from dataclasses import dataclass, replace

from comken.core.table import Table
from comken.core.text import normalize
from comken.exceptions import ComkenError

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

# ━━ 案件のクエリの列 ━━
# Access のクエリの列名と同じにする（Python はこの名前で読む）
COL_RECEIPT_NO = "受付番号"
COL_CUSTOMER_ID = "お客様ID"
COL_CONTRACTOR = "工事委託会社"
COL_TEAM = "施工担当班"  # 空なら、リモート局の施工班で補った値
COL_BRANCH = "管轄支店"
COL_TV_NEED = "光テレビ要否"
# ここから下は、マスタから引いた値。マスタに無い・値が空なら空（Null）になる
COL_LEAD_DAYS = "日数"  # TM_工事委託会社。アポまで空ける日数
COL_ENABLED = "有効"  # TM_工事委託会社。Yes/No 型
COL_WORK_COMPANY_ID = "作業会社ID"  # TM_作業会社の SalesforceID（施工担当班で引く）
COL_OWNER_ID = "所有者ID"  # TM_所有者の SalesforceID（管轄支店で引く）
COLUMNS = [
    COL_RECEIPT_NO,
    COL_CUSTOMER_ID,
    COL_CONTRACTOR,
    COL_TEAM,
    COL_BRANCH,
    COL_TV_NEED,
    COL_LEAD_DAYS,
    COL_ENABLED,
    COL_WORK_COMPANY_ID,
    COL_OWNER_ID,
]


@dataclass(frozen=True)
class Job:
    """案件 1 件（回線工事か光テレビの 1 つ分）。"""

    receipt_no: str
    work_type: str  # LINE_WORK か TV_WORK
    customer_id: str
    contractor: str  # 工事委託会社
    team: str  # 施工担当班（クエリでリモート局から補った値のこともある）
    branch: str  # 管轄支店
    lead_days: int | None = None  # アポまで空ける日数。None はマスタに無い
    enabled: bool | None = None  # 工事委託会社が有効か。None はマスタに無い
    work_company_id: str = ""  # 作業会社の Salesforce の ID。空はマスタに無い
    owner_id: str = ""  # 所有者（ユーザー）の Salesforce の ID。空はマスタに無い
    # 同じ案件の行どうしで値が食い違った列（「・」区切り）。あれば作らずに人に確かめてもらう
    conflict: str = ""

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


# 食い違いを見る Job の項目 → クエリの列（CSV の理由に、列の名前で出す）
_COMPARED_COLUMNS = {
    "contractor": COL_CONTRACTOR,
    "team": COL_TEAM,
    "branch": COL_BRANCH,
    "lead_days": COL_LEAD_DAYS,
    "enabled": COL_ENABLED,
    "work_company_id": COL_WORK_COMPANY_ID,
    "owner_id": COL_OWNER_ID,
}


def to_jobs(table: Table) -> list[Job]:
    """案件のクエリの表を案件にする。

    1 行から回線工事の 1 件を作り、光テレビが要る行は光テレビの 1 件も作る。
    同じ案件（受付番号・工事・お客様ID が同じ）の行は 1 件にまとめる。まとめた行どうしで
    値が違えば（マスタに同じキーが 2 行あるなど）、どの値で作ればよいか決められないので、
    食い違った列を ``Job.conflict`` に残す。
    """
    if len(table) == 0:
        # 0 件のときは Access から列名が取れないので、列の確認はしない
        return []
    # 列が足りなければ、ある列の一覧を付けて止まる
    table = table.select(*COLUMNS)

    # 同じ案件をまとめるための入れ物。キーは「同じ案件か」を見分ける項目
    jobs: dict[tuple[str, ...], Job] = {}
    conflicts: dict[tuple[str, ...], set[str]] = {}
    for row in table:
        # 「要」のときだけ、光テレビの案件も作る
        needs_tv = normalize(row[COL_TV_NEED]) == TV_NEEDED
        for work_type in (LINE_WORK, TV_WORK) if needs_tv else (LINE_WORK,):
            # normalize で、全角・前後の空白・数値を同じ書き方にそろえる
            job = Job(
                receipt_no=normalize(row[COL_RECEIPT_NO]),
                work_type=work_type,
                customer_id=normalize(row[COL_CUSTOMER_ID]),
                contractor=normalize(row[COL_CONTRACTOR]),
                team=normalize(row[COL_TEAM]),
                branch=normalize(row[COL_BRANCH]),
                lead_days=_lead_days(row),
                enabled=_enabled(row),
                work_company_id=normalize(row[COL_WORK_COMPANY_ID]),
                owner_id=normalize(row[COL_OWNER_ID]),
            )
            key = (job.receipt_no, job.work_type, job.customer_id)
            # 結合で同じ案件が何行も出ることがあるので、先の行を使う
            first = jobs.setdefault(key, job)
            differing = [
                column
                for name, column in _COMPARED_COLUMNS.items()
                if getattr(first, name) != getattr(job, name)
            ]
            if differing:
                conflicts.setdefault(key, set()).update(differing)
    logger.info("案件を読みました: %d 件（クエリは %d 行）", len(jobs), len(table))
    return [
        replace(job, conflict="・".join(c for c in COLUMNS if c in conflicts[key]))
        if key in conflicts
        else job
        for key, job in jobs.items()
    ]


def _lead_days(row: dict[str, object]) -> int | None:
    """「日数」を数にする。空ならマスタに無い（None）。

    数でない値（「15日」「未定」）ではアポの日付を計算できない。どの会社のどの値が
    悪いのかを示して止められるよう、Access の直し方まで書く。
    """
    value = row[COL_LEAD_DAYS]
    if normalize(value) == "":
        return None
    try:
        return int(normalize(value))
    except ValueError:
        raise ComkenError(
            f"TM_工事委託会社 の「{COL_LEAD_DAYS}」が数ではありません"
            f"（工事委託会社「{normalize(row[COL_CONTRACTOR])}」の値: {value!r}）。\n"
            f"対処: Access の TM_工事委託会社 の「{COL_LEAD_DAYS}」列を数にしてください。"
        ) from None


def _enabled(row: dict[str, object]) -> bool | None:
    """「有効」列（Yes/No 型）を、True / False のまま返す。空ならマスタに無い（None）。

    Yes/No 型の列は、テーブルの行があれば空にならない。空なのは、結合でマスタに行が
    無かったとき。normalize で文字にすると True が "True" になり、どの文字なら有効かを
    別に決めておく必要が出るので、そのまま使う。
    Yes/No 型でない値（文字・数値）が来たら、列の型が違うので止まる（勝手に有効・無効を
    決めると、作るべきタスクを作らないことがある）。
    """
    value = row[COL_ENABLED]
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return value
    raise ComkenError(
        f"TM_工事委託会社 の「{COL_ENABLED}」列が Yes/No 型ではありません"
        f"（工事委託会社「{normalize(row[COL_CONTRACTOR])}」の値: {value!r}）。\n"
        f"対処: Access で「{COL_ENABLED}」列のデータ型を Yes/No 型にしてください"
        "（クエリで IIf などを通すと数になるので、列をそのまま出してください）。"
    )
