"""受付システムの受付に、Salesforce の日程調整依頼タスク（タスク2）があるかを突き合わせ、
無い受付にはタスクを作る。

受付 100 件ずつ、その分のタスクとコンタクトを Salesforce から取り、受付ごとに判定する
（判定の順は ``decide`` と README の表）。判定は CSV に書く（dry-run 中も書く）。
"""

import logging
import re
from collections import Counter
from dataclasses import dataclass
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

# ── Salesforce の API 名（TODO: 全部仮の名前。ここだけ直せば SOQL も作るレコードも変わる）──
TASK_OBJECT = "Task2__c"
TASK_SUBJECT = "Subject__c"
TASK_KEY = "LinkKey__c"
TASK_CONTACT = "Contact__c"
CONTACT_CUSTOMER_CODE = "CustomerCode__c"
# タスクから紐付いたコンタクトのカスタマーコードをたどる名前（参照項目の __c を __r にする）
TASK_CUSTOMER_CODE = f"{TASK_CONTACT.removesuffix('__c')}__r.{CONTACT_CUSTOMER_CODE}"

SCHEDULE_SUBJECT = "日程調整依頼"

# 連携が正しくできていないタスクに入っている連携キー。これらはお客様ID で突き合わせる
INVALID_KEYS = frozenset({"", "9" * 12, "9" * 10, "01"})

# 1 回の SOQL に並べる受付の数。SOQL は URL に載るので、長くしすぎると Salesforce に断られる
CHUNK_SIZE = 100

# ── 出力（判定の CSV）──
COL_STATUS = "判定"
COL_CONTACT_ID = "コンタクトId"
COL_TASK_ID = "作成したタスクId"
COL_ERROR = "作れなかった理由"
OUTPUT_COLUMNS = [
    COL_RECEIPT_NO,
    COL_CUSTOMER_ID,
    COL_STATUS,
    COL_CONTACT_ID,
    COL_TASK_ID,
    COL_ERROR,
]
OUTPUT_NAME_FORMAT = "タスク判定_%Y%m%d_%H%M%S.csv"


class Status:
    """受付ごとの判定。CSV の「判定」列にこの文字が入る。"""

    MATCHED_BY_KEY = "作成済み（連携キー）"
    KEY_WITHOUT_CONTACT = "要確認（連携キーのタスクにコンタクトが無い）"
    MATCHED_BY_CUSTOMER = "作成済み（お客様ID）"
    NO_CONTACT = "コンタクトが無い"
    MANY_CONTACTS = "コンタクトが複数ある"
    TO_CREATE = "作成対象（dry-run のため作っていない）"
    CREATED = "作成した"
    FAILED = "作れなかった"


@dataclass(frozen=True)
class Task:
    """Salesforce の日程調整依頼タスクのうち、判定に使うところ。"""

    key: str  # 連携キー
    has_contact: bool  # コンタクトが紐付いているか
    customer_id: str  # 紐付いたコンタクトのカスタマーコード


def run() -> Path:
    """受付とタスクを突き合わせ、足りないタスクを作り、判定の CSV のパスを返す。"""
    receipts = read_receipts(config.FILES.ACCESS_PATH)
    logger.info("受付を読みました: %d 件", len(receipts))

    result: list[dict[str, str]] = []
    with SALESFORCE_SITE(sandbox=SALESFORCE_SANDBOX) as salesforce:
        for start in range(0, len(receipts), CHUNK_SIZE):
            chunk = receipts[start : start + CHUNK_SIZE]
            tasks = find_tasks(salesforce, chunk)
            contacts = find_contacts(salesforce, [customer_id for _, customer_id in chunk])
            for receipt_no, customer_id in chunk:
                status, contact_id = decide(receipt_no, customer_id, tasks, contacts)
                result.append(
                    {
                        COL_RECEIPT_NO: receipt_no,
                        COL_CUSTOMER_ID: customer_id,
                        COL_STATUS: status,
                        COL_CONTACT_ID: contact_id,
                    }
                )
        create_tasks(salesforce, result)

    counts = Counter(row[COL_STATUS] for row in result)
    for status, count in counts.items():
        logger.info("%s: %d 件", status, count)
    if counts[Status.KEY_WITHOUT_CONTACT]:
        logger.warning(
            "「%s」の受付があります。判定の CSV で確かめ、タスクにコンタクトを紐付けてください",
            Status.KEY_WITHOUT_CONTACT,
        )
    return write_result(result, config.FILES.OUTPUT_FOLDER)


def read_receipts(access_path: Path) -> list[tuple[str, str]]:
    """Access のクエリから（受付番号, お客様ID）を読む。同じ受付は 1 つにまとめる。"""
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
    # パススルーの結合で同じ受付が何行も出ることがあるので、順を保ったまま重複を除く
    receipts = ((normalize(row[COL_RECEIPT_NO]), normalize(row[COL_CUSTOMER_ID])) for row in table)
    return list(dict.fromkeys(receipts))


def decide(
    receipt_no: str, customer_id: str, tasks: list[Task], contacts: dict[str, list[str]]
) -> tuple[str, str]:
    """受付 1 件の判定と、タスクを作るときに紐付けるコンタクトの Id を返す。"""
    # 1. 連携キーの先頭10桁が受付番号と同じタスクがある
    same_receipt = [task for task in tasks if task.key[:10] == receipt_no]
    if same_receipt:
        if any(task.has_contact for task in same_receipt):
            return Status.MATCHED_BY_KEY, ""
        # 新しく作ると同じ受付のタスクが 2 つになるので、作らずに人に直してもらう
        return Status.KEY_WITHOUT_CONTACT, ""

    # 2. 連携キーが使えないタスクが、同じお客様のコンタクトに紐付いている
    #    （連携キーが正しく入ったタスクは別の受付のものなので数えない）
    if customer_id and any(
        task.key in INVALID_KEYS and task.customer_id == customer_id for task in tasks
    ):
        return Status.MATCHED_BY_CUSTOMER, ""

    # 3. お客様ID のコンタクトが 1 件だけなら、そのコンタクトに紐付けて作る
    contact_ids = contacts.get(customer_id, [])
    if not contact_ids:
        return Status.NO_CONTACT, ""
    if len(contact_ids) > 1:
        # どのコンタクトが申し込み顧客か決められないので、人に確かめてもらう
        return Status.MANY_CONTACTS, ""
    return Status.TO_CREATE, contact_ids[0]


def find_tasks(salesforce: SalesforceBase, receipts: list[tuple[str, str]]) -> list[Task]:
    """受付番号（連携キーの先頭10桁）かお客様ID に当たる、日程調整依頼タスクを取る。"""
    # 数字10桁でない受付番号は連携キーと一致しようがない（LIKE に入れると _ などが
    # ワイルドカードとして働くので、数字10桁だけを並べる）
    conditions = [
        f"{TASK_KEY} LIKE '{receipt_no}%'"
        for receipt_no, _ in receipts
        if re.fullmatch(r"\d{10}", receipt_no)
    ]
    customer_ids = [customer_id for _, customer_id in receipts if customer_id]
    if customer_ids:
        conditions.append(f"{TASK_CUSTOMER_CODE} IN ({soql_list(customer_ids)})")
    if not conditions:
        return []
    rows = salesforce.query_rows(f"""
SELECT {TASK_KEY}, {TASK_CONTACT}, {TASK_CUSTOMER_CODE}
FROM {TASK_OBJECT}
WHERE {TASK_SUBJECT} LIKE '%{SCHEDULE_SUBJECT}%'
AND ({" OR ".join(conditions)})
""")
    return [
        Task(
            key=str(row.get(TASK_KEY, "")).strip(),
            has_contact=bool(row.get(TASK_CONTACT)),
            customer_id=normalize(row.get(TASK_CUSTOMER_CODE)),
        )
        for row in rows
    ]


def find_contacts(salesforce: SalesforceBase, customer_ids: list[str]) -> dict[str, list[str]]:
    """お客様ID（カスタマーコード）ごとの、コンタクトの Id を取る。"""
    customer_ids = [customer_id for customer_id in customer_ids if customer_id]
    if not customer_ids:
        return {}
    contacts: dict[str, list[str]] = {}
    for row in salesforce.query_rows(f"""
SELECT Id, {CONTACT_CUSTOMER_CODE}
FROM Contact
WHERE {CONTACT_CUSTOMER_CODE} IN ({soql_list(customer_ids)})
"""):
        contacts.setdefault(normalize(row.get(CONTACT_CUSTOMER_CODE)), []).append(str(row["Id"]))
    return contacts


def create_tasks(salesforce: SalesforceBase, result: list[dict[str, str]]) -> None:
    """「作成対象」の受付にタスクをまとめて作り、判定と作ったタスクの Id を書き込む。

    dry-run 中は作らないので、判定は「作成対象」のまま。
    一部が断られても残りは作られ、断られた受付は判定と理由を CSV に書く。
    作り終えたタスクは次の実行で「作成済み（お客様ID）」になるので、そのままやり直せる。
    """
    targets = [row for row in result if row[COL_STATUS] == Status.TO_CREATE]
    records = [
        {TASK_SUBJECT: SCHEDULE_SUBJECT, TASK_CONTACT: row[COL_CONTACT_ID]} for row in targets
    ]
    failures: dict[int, str] = {}
    try:
        task_ids = salesforce.insert_many(TASK_OBJECT, records)
    except SalesforceInsertError as error:
        logger.error("%s", error)
        task_ids = error.record_ids  # 作れた分は Salesforce に残っているので、その Id も書く
        failures = dict(error.failures)
    if is_dry_run():
        return
    for index, (row, task_id) in enumerate(zip(targets, task_ids, strict=True)):
        row[COL_STATUS] = Status.FAILED if index in failures else Status.CREATED
        row[COL_TASK_ID] = task_id
        row[COL_ERROR] = failures.get(index, "")


def soql_list(values: list[str]) -> str:
    """値を SOQL の IN に並べる形（'A', 'B'）にする（\\ と ' はエスケープする）。"""
    escaped = (value.replace("\\", "\\\\").replace("'", "\\'") for value in dict.fromkeys(values))
    return ", ".join(f"'{value}'" for value in escaped)


def write_result(result: list[dict[str, str]], output_folder: Path) -> Path:
    """判定を CSV に書いてパスを返す。

    dry-run 中も書く。作る前に「どの受付にタスクを作るか」を確かめるための出力なので。
    """
    output_folder.mkdir(parents=True, exist_ok=True)
    path = output_folder / now().strftime(OUTPUT_NAME_FORMAT)
    rows = [{column: row.get(column, "") for column in OUTPUT_COLUMNS} for row in result]
    with dry_run(False), CSV(path) as csv_file:
        csv_file.replace(Table(OUTPUT_COLUMNS, rows))
    logger.info("判定を書きました: %s", path)
    return path
