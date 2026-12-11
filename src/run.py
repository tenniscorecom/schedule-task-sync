"""受付システムの受付に、Salesforce の日程調整依頼タスク（タスク2）があるかを突き合わせ、
無い受付にはタスクを作る。

流れ:
    1. Access の保存済みクエリ（Oracle へのパススルー）から受付を読む
    2. 受付番号と「連携キーの先頭10桁」が一致する日程調整依頼タスクがあれば作成済み。
       ただし、どのタスクにもコンタクトが紐付いていなければ要確認として警告する（タスクは作らない）
    3. 2 で見つからない受付は、お客様ID とコンタクトのカスタマーコードが一致し、
       連携キーが使えない値（空欄・9 が並ぶだけ・01）の日程調整依頼タスクがあれば作成済み
    4. どちらも無い受付は、お客様ID のコンタクトに紐付けてタスクを作る
    5. 受付ごとの判定を CSV に書く（dry-run 中も書く）

Salesforce へは「この受付のキーだけ」を IN / LIKE でまとめて問い合わせる
（``QUERY_CHUNK_SIZE`` 件ずつ）。タスクやコンタクトを全件取ると何十万件をメモリに載せることになり、
1 件ずつ取ると受付の数だけ API を呼ぶことになるため。

NOTE: Salesforce の API 名（``Task2__c`` / ``LinkKey__c`` など）は仮の名前。
実名に直すときは ``__c`` で検索して、SOQL の文字列と下の定数の両方を直す。
"""

import logging
import re
from collections.abc import Iterable, Iterator
from pathlib import Path

from comken import config, dry_run
from comken.core.dates.clock import now
from comken.core.table import Table
from comken.core.text import normalize
from comken.exceptions import ComkenError, SalesforceInsertError
from comken.runtime import is_dry_run
from comken.toolbox.access import AccessDatabase
from comken.toolbox.csv import CSV
from comken.toolbox.salesforce.client import SalesforceBase
from comken.toolbox.salesforce.sites import Solution

logger = logging.getLogger(__name__)

# 接続する組織。本番で動かすときは SALESFORCE_SANDBOX を False にする
SALESFORCE_SITE = Solution
SALESFORCE_SANDBOX = True

# ── Access ──
# TODO: 実際の保存済みクエリ名に直す
ACCESS_QUERY = "Q_受付"
COL_RECEIPT_NO = "受付番号"
COL_CUSTOMER_ID = "お客様ID"
RECEIPT_NO_PATTERN = re.compile(r"\d{10}")

# ── Salesforce（仮の API 名）──
TASK_OBJECT = "Task2__c"
TASK_SUBJECT_FIELD = "Subject__c"
TASK_KEY_FIELD = "LinkKey__c"
TASK_CONTACT_FIELD = "Contact__c"
TASK_CUSTOMER_CODE_FIELD = "Contact__r.CustomerCode__c"
CONTACT_CUSTOMER_CODE_FIELD = "CustomerCode__c"
SCHEDULE_SUBJECT = "日程調整依頼"

# 連携が正しくできていないタスクに入っている連携キー。これらはお客様ID で突き合わせる
INVALID_KEYS = frozenset({"", "9" * 12, "9" * 10, "01"})

# IN / LIKE に並べる値の数。SOQL は URL に載るので、長くしすぎると Salesforce に断られる
QUERY_CHUNK_SIZE = 100

# ── 出力 ──
COL_STATUS = "判定"
COL_CONTACT_ID = "コンタクトId"
COL_TASK_ID = "作成したタスクId"
COL_ERROR = "作れなかった理由"
OUTPUT_NAME_FORMAT = "タスク判定_%Y%m%d_%H%M%S.csv"
# 判定の CSV の列
OUTPUT_COLUMNS = [
    COL_RECEIPT_NO,
    COL_CUSTOMER_ID,
    COL_STATUS,
    COL_CONTACT_ID,
    COL_TASK_ID,
    COL_ERROR,
]

# 受付 1 件。キーは OUTPUT_COLUMNS（read_receipts の時点では受付番号とお客様ID だけ）
Receipt = dict[str, str]

TASKS_BY_KEY_SOQL = """
SELECT Id, LinkKey__c, Contact__c
FROM Task2__c
WHERE Subject__c LIKE '%日程調整依頼%'
AND ({conditions})
"""

TASKS_BY_CUSTOMER_SOQL = """
SELECT Id, LinkKey__c, Contact__r.CustomerCode__c
FROM Task2__c
WHERE Subject__c LIKE '%日程調整依頼%'
AND Contact__r.CustomerCode__c IN ({values})
"""

CONTACTS_SOQL = """
SELECT Id, CustomerCode__c
FROM Contact
WHERE CustomerCode__c IN ({values})
"""


class Status:
    """受付ごとの判定。CSV の「判定」列にこの文字が入る。"""

    MATCHED_BY_KEY = "作成済み（連携キー）"
    KEY_WITHOUT_CONTACT = "要確認（連携キーのタスクにコンタクトが無い）"
    MATCHED_BY_CUSTOMER = "作成済み（お客様ID）"
    TO_CREATE = "作成対象（dry-run のため作っていない）"
    CREATED = "作成した"
    FAILED = "作れなかった"
    NO_CONTACT = "コンタクトが無い"
    MANY_CONTACTS = "コンタクトが複数ある"


def run() -> Path:
    """受付とタスクを突き合わせ、足りないタスクを作り、判定の CSV のパスを返す。"""
    receipts = read_receipts(config.FILES.ACCESS_PATH)
    logger.info("受付を読みました: %d 件", len(receipts))
    with SALESFORCE_SITE(sandbox=SALESFORCE_SANDBOX) as salesforce:
        result = judge(salesforce, receipts)
        create_tasks(salesforce, result)
    return _write_result(result, config.FILES.OUTPUT_FOLDER)


def read_receipts(access_path: Path) -> list[Receipt]:
    """Access のクエリから受付番号とお客様ID を読む（比べるための文字列にそろえる）。"""
    with AccessDatabase(access_path) as database:
        table = database.read_table(ACCESS_QUERY)
    if len(table) == 0:
        # 0 件のときは Access から列名が取れないので、列の確認はしない
        return []
    missing = [
        column for column in (COL_RECEIPT_NO, COL_CUSTOMER_ID) if column not in table.columns
    ]
    if missing:
        raise ComkenError(
            f"Access のクエリ「{ACCESS_QUERY}」に列がありません: {', '.join(missing)}"
            f"（ファイル: {access_path}）。クエリの列名が変わっていないか確認してください"
        )
    receipts: list[Receipt] = []
    seen: set[tuple[str, str]] = set()
    for row in table:
        receipt_no = normalize(row[COL_RECEIPT_NO])
        customer_id = normalize(row[COL_CUSTOMER_ID])
        # パススルーの結合で同じ受付が何行も出ることがある。同じ受付にタスクを 2 つ作らないため
        if (receipt_no, customer_id) in seen:
            continue
        seen.add((receipt_no, customer_id))
        receipts.append({COL_RECEIPT_NO: receipt_no, COL_CUSTOMER_ID: customer_id})
    return receipts


def judge(salesforce: SalesforceBase, receipts: list[Receipt]) -> list[Receipt]:
    """受付ごとに判定を付け、作る受付にはコンタクトの Id を付けた行を返す。"""
    result = [
        {**receipt, COL_STATUS: "", COL_CONTACT_ID: "", COL_TASK_ID: "", COL_ERROR: ""}
        for receipt in receipts
    ]

    linked_by_receipt = _receipts_with_task(salesforce, [row[COL_RECEIPT_NO] for row in result])
    unlinked_count = 0
    for row in result:
        linked = linked_by_receipt.get(row[COL_RECEIPT_NO])
        if linked is None:
            continue
        if linked:
            row[COL_STATUS] = Status.MATCHED_BY_KEY
        else:
            # 連携キーはあるのに申し込み顧客に紐付いていない。新しく作ると同じ受付のタスクが
            # 2 つになるので作らず、人に直してもらう
            row[COL_STATUS] = Status.KEY_WITHOUT_CONTACT
            unlinked_count += 1
    if unlinked_count:
        logger.warning(
            "連携キーのタスクはあるが、コンタクトが紐付いていない受付があります: %d 件"
            "（判定の CSV で「%s」の行を確認してください）",
            unlinked_count,
            Status.KEY_WITHOUT_CONTACT,
        )

    remaining = [row for row in result if not row[COL_STATUS]]
    covered_customers = _customers_with_unlinked_task(
        salesforce, [row[COL_CUSTOMER_ID] for row in remaining]
    )
    for row in remaining:
        if row[COL_CUSTOMER_ID] in covered_customers:
            row[COL_STATUS] = Status.MATCHED_BY_CUSTOMER

    remaining = [row for row in result if not row[COL_STATUS]]
    contacts = _contact_ids_by_customer(salesforce, [row[COL_CUSTOMER_ID] for row in remaining])
    for row in remaining:
        contact_ids = contacts.get(row[COL_CUSTOMER_ID], [])
        if not contact_ids:
            row[COL_STATUS] = Status.NO_CONTACT
        elif len(contact_ids) > 1:
            # どのコンタクトが申し込み顧客か決められないので、人に確かめてもらう
            row[COL_STATUS] = Status.MANY_CONTACTS
        else:
            row[COL_STATUS] = Status.TO_CREATE
            row[COL_CONTACT_ID] = contact_ids[0]
    return result


def create_tasks(salesforce: SalesforceBase, result: list[Receipt]) -> None:
    """「作成対象」の受付にタスクをまとめて作り、判定と作ったタスクの Id を書き込む。

    dry-run 中は comken の ``insert_many`` が作らずにログだけ出すので、
    判定は「作成対象」のまま残る。
    一部が作れなくても残りは作られ、作れなかった行は判定と理由を CSV に書く。
    途中で止まっても、作り終えたタスクは次の実行で「作成済み（お客様ID）」になるので、
    同じタスクを二重に作らずにやり直せる。
    """
    targets = [row for row in result if row[COL_STATUS] == Status.TO_CREATE]
    logger.info("タスクの作成対象: %d 件", len(targets))
    records = [
        {TASK_SUBJECT_FIELD: SCHEDULE_SUBJECT, TASK_CONTACT_FIELD: row[COL_CONTACT_ID]}
        for row in targets
    ]
    failures: dict[int, str] = {}
    try:
        task_ids = salesforce.insert_many(TASK_OBJECT, records)
    except SalesforceInsertError as error:
        # 作れた分は Salesforce に残っているので、その Id も CSV に書く
        logger.error("%s", error)
        task_ids = error.record_ids
        failures = dict(error.failures)
    if is_dry_run():
        return
    for index, (row, task_id) in enumerate(zip(targets, task_ids, strict=True)):
        if index in failures:
            row[COL_STATUS] = Status.FAILED
            row[COL_ERROR] = failures[index]
        else:
            row[COL_STATUS] = Status.CREATED
            row[COL_TASK_ID] = task_id
    logger.info("タスクを作りました: %d 件", len(targets) - len(failures))


def _receipts_with_task(salesforce: SalesforceBase, receipt_numbers: list[str]) -> dict[str, bool]:
    """連携キーの先頭10桁で、日程調整依頼タスクがある受付番号を返す。

    値は「コンタクトが紐付いたタスクが 1 つでもあるか」。
    """
    # 10桁でない受付番号は連携キーと一致しようがない（LIKE に入れると _ などが
    # ワイルドカードとして働くので、数字10桁だけを並べる）
    prefixes = [value for value in _unique(receipt_numbers) if RECEIPT_NO_PATTERN.fullmatch(value)]
    linked: dict[str, bool] = {}
    for chunk in _chunks(prefixes):
        conditions = " OR ".join(f"LinkKey__c LIKE '{prefix}%'" for prefix in chunk)
        for task in salesforce.query_rows(TASKS_BY_KEY_SOQL.format(conditions=conditions)):
            receipt_no = str(task.get(TASK_KEY_FIELD, "")).strip()[:10]
            has_contact = bool(str(task.get(TASK_CONTACT_FIELD, "")).strip())
            linked[receipt_no] = linked.get(receipt_no, False) or has_contact
    return linked


def _customers_with_unlinked_task(salesforce: SalesforceBase, customer_ids: list[str]) -> set[str]:
    """連携キーが使えない日程調整依頼タスクがある、お客様ID（カスタマーコード）を返す。

    連携キーが正しく入っているタスクは別の受付のものなので数えない。
    """
    covered: set[str] = set()
    for chunk in _chunks(_unique(customer_ids)):
        values = ", ".join(_soql_string(value) for value in chunk)
        for task in salesforce.query_rows(TASKS_BY_CUSTOMER_SOQL.format(values=values)):
            key = str(task.get(TASK_KEY_FIELD, "")).strip()
            if key in INVALID_KEYS:
                covered.add(normalize(task.get(TASK_CUSTOMER_CODE_FIELD)))
    return covered


def _contact_ids_by_customer(
    salesforce: SalesforceBase, customer_ids: list[str]
) -> dict[str, list[str]]:
    """お客様ID（カスタマーコード）ごとのコンタクトの Id を返す。"""
    contacts: dict[str, list[str]] = {}
    for chunk in _chunks(_unique(customer_ids)):
        values = ", ".join(_soql_string(value) for value in chunk)
        for contact in salesforce.query_rows(CONTACTS_SOQL.format(values=values)):
            code = normalize(contact.get(CONTACT_CUSTOMER_CODE_FIELD))
            contacts.setdefault(code, []).append(str(contact["Id"]))
    return contacts


def _unique(values: Iterable[str]) -> list[str]:
    """空でない値を、重複を除いて並べる（問い合わせの順を毎回同じにするため並べ替える）。"""
    return sorted({value for value in values if value})


def _chunks(values: list[str]) -> Iterator[list[str]]:
    """値を ``QUERY_CHUNK_SIZE`` 件ずつに分ける。"""
    for start in range(0, len(values), QUERY_CHUNK_SIZE):
        yield values[start : start + QUERY_CHUNK_SIZE]


def _soql_string(value: str) -> str:
    """SOQL の文字列リテラルにする（\\ と ' をエスケープする）。"""
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"'{escaped}'"


def _write_result(result: list[Receipt], output_folder: Path) -> Path:
    """判定を CSV に書いてパスを返す。

    dry-run 中も書く。作る前に「どの受付にタスクを作るか」を確かめるための出力なので。
    """
    output_folder.mkdir(parents=True, exist_ok=True)
    path = output_folder / now().strftime(OUTPUT_NAME_FORMAT)
    with dry_run(False), CSV(path) as csv_file:
        csv_file.replace(Table(OUTPUT_COLUMNS, result))
    logger.info("判定を書きました: %s", path)
    return path
