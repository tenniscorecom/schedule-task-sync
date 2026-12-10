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

import pandas as pd
from comken import config, dry_run
from comken.core.dates.clock import now
from comken.core.text import normalize
from comken.exceptions import ComkenError
from comken.runtime import is_dry_run
from comken.toolbox.access import AccessDatabase
from comken.toolbox.csv import CSV
from comken.toolbox.salesforce.client import SalesforceBase
from comken.toolbox.salesforce.sites import SolutionSandbox

logger = logging.getLogger(__name__)

# 接続する組織。本番で動かすときは Solution に替える
SALESFORCE_SITE = SolutionSandbox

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
OUTPUT_NAME_FORMAT = "タスク判定_%Y%m%d_%H%M%S.csv"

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
    NO_CONTACT = "コンタクトが無い"
    MANY_CONTACTS = "コンタクトが複数ある"


def run() -> Path:
    """受付とタスクを突き合わせ、足りないタスクを作り、判定の CSV のパスを返す。"""
    receipts = read_receipts(config.FILES.ACCESS_PATH)
    logger.info("受付を読みました: %d 件", len(receipts))
    with SALESFORCE_SITE() as salesforce:
        result = judge(salesforce, receipts)
        create_tasks(salesforce, result)
    return _write_result(result, config.FILES.OUTPUT_FOLDER)


def read_receipts(access_path: Path) -> pd.DataFrame:
    """Access のクエリから受付番号とお客様ID を読む（比べるための文字列にそろえる）。"""
    with AccessDatabase(access_path) as database:
        frame = database.read_table(ACCESS_QUERY)
    missing = [column for column in (COL_RECEIPT_NO, COL_CUSTOMER_ID) if column not in frame]
    if missing:
        raise ComkenError(
            f"Access のクエリ「{ACCESS_QUERY}」に列がありません: {', '.join(missing)}"
            f"（ファイル: {access_path}）。クエリの列名が変わっていないか確認してください"
        )
    receipts = pd.DataFrame(
        {
            COL_RECEIPT_NO: frame[COL_RECEIPT_NO].map(normalize),
            COL_CUSTOMER_ID: frame[COL_CUSTOMER_ID].map(normalize),
        }
    )
    # パススルーの結合で同じ受付が何行も出ることがある。同じ受付にタスクを 2 つ作らないため
    return receipts.drop_duplicates().reset_index(drop=True)


def judge(salesforce: SalesforceBase, receipts: pd.DataFrame) -> pd.DataFrame:
    """受付ごとに判定を付け、作る受付にはコンタクトの Id を付けた表を返す。"""
    result = receipts.copy()
    result[COL_STATUS] = ""
    result[COL_CONTACT_ID] = ""
    result[COL_TASK_ID] = ""

    linked_by_receipt = _receipts_with_task(salesforce, result[COL_RECEIPT_NO])
    has_task = result[COL_RECEIPT_NO].isin(linked_by_receipt)
    is_linked = result[COL_RECEIPT_NO].isin(
        {receipt_no for receipt_no, linked in linked_by_receipt.items() if linked}
    )
    result.loc[has_task & is_linked, COL_STATUS] = Status.MATCHED_BY_KEY
    # 連携キーはあるのに申し込み顧客に紐付いていない。新しく作ると同じ受付のタスクが
    # 2 つになるので作らず、人に直してもらう
    unlinked = has_task & ~is_linked
    result.loc[unlinked, COL_STATUS] = Status.KEY_WITHOUT_CONTACT
    if unlinked.any():
        logger.warning(
            "連携キーのタスクはあるが、コンタクトが紐付いていない受付があります: %d 件"
            "（判定の CSV で「%s」の行を確認してください）",
            int(unlinked.sum()),
            Status.KEY_WITHOUT_CONTACT,
        )

    remaining = result[COL_STATUS] == ""
    covered_customers = _customers_with_unlinked_task(
        salesforce, result.loc[remaining, COL_CUSTOMER_ID]
    )
    matched = remaining & result[COL_CUSTOMER_ID].isin(covered_customers)
    result.loc[matched, COL_STATUS] = Status.MATCHED_BY_CUSTOMER

    remaining = result[COL_STATUS] == ""
    contacts = _contact_ids_by_customer(salesforce, result.loc[remaining, COL_CUSTOMER_ID])
    for index in result.index[remaining]:
        contact_ids = contacts.get(str(result.at[index, COL_CUSTOMER_ID]), [])
        if not contact_ids:
            result.at[index, COL_STATUS] = Status.NO_CONTACT
        elif len(contact_ids) > 1:
            # どのコンタクトが申し込み顧客か決められないので、人に確かめてもらう
            result.at[index, COL_STATUS] = Status.MANY_CONTACTS
        else:
            result.at[index, COL_STATUS] = Status.TO_CREATE
            result.at[index, COL_CONTACT_ID] = contact_ids[0]
    return result


def create_tasks(salesforce: SalesforceBase, result: pd.DataFrame) -> None:
    """「作成対象」の受付にタスクを作り、判定と作ったタスクの Id を書き込む。

    dry-run 中は comken の ``insert`` が作らずにログだけ出すので、判定は「作成対象」のまま残る。
    途中で失敗しても、作り終えたタスクは次の実行で「作成済み（お客様ID）」になるので、
    同じタスクを二重に作らずにやり直せる。
    """
    targets = result.index[result[COL_STATUS] == Status.TO_CREATE]
    for index in targets:
        task_id = salesforce.insert(
            TASK_OBJECT,
            {
                TASK_SUBJECT_FIELD: SCHEDULE_SUBJECT,
                TASK_CONTACT_FIELD: result.at[index, COL_CONTACT_ID],
            },
        )
        if is_dry_run():
            continue
        result.at[index, COL_STATUS] = Status.CREATED
        result.at[index, COL_TASK_ID] = task_id
        logger.info(
            "タスクを作りました: 受付番号=%s, タスクId=%s",
            result.at[index, COL_RECEIPT_NO],
            task_id,
        )
    logger.info("タスクの作成対象: %d 件", len(targets))


def _receipts_with_task(salesforce: SalesforceBase, receipt_numbers: pd.Series) -> dict[str, bool]:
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


def _customers_with_unlinked_task(salesforce: SalesforceBase, customer_ids: pd.Series) -> set[str]:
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
    salesforce: SalesforceBase, customer_ids: pd.Series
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


def _write_result(result: pd.DataFrame, output_folder: Path) -> Path:
    """判定を CSV に書いてパスを返す。

    dry-run 中も書く。作る前に「どの受付にタスクを作るか」を確かめるための出力なので。
    """
    output_folder.mkdir(parents=True, exist_ok=True)
    path = output_folder / now().strftime(OUTPUT_NAME_FORMAT)
    with dry_run(False), CSV(path) as csv_file:
        csv_file.replace(result)
    logger.info("判定を書きました: %s", path)
    return path
