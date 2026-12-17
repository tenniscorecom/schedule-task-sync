"""Salesforce のタスク2・コンタクトを取る。API 名はここにだけ書く。

API 名は全部仮。ここだけ直せば、SOQL も作るレコードも変わる。
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass

from comken.core.text import normalize
from comken.toolbox.salesforce.client import SalesforceBase

# ── API 名 ── TODO: 実際の名前に直す
TASK_OBJECT = "Task2__c"
TASK_SUBJECT = "Subject__c"
TASK_KEY = "LinkKey__c"  # 連携キー（受付番号 10 桁 + 受付区分 + 工事）
TASK_CONTACT = "Contact__c"
TASK_BODY = "Body__c"
TASK_WORK_COMPANY = "WorkCompany__c"
TASK_OWNER = "OwnerId"
CONTACT_CUSTOMER_CODE = "CustomerCode__c"
# タスクから紐付いたコンタクトのカスタマーコードをたどる名前（参照項目の __c を __r にする）
TASK_CUSTOMER_CODE = f"{TASK_CONTACT.removesuffix('__c')}__r.{CONTACT_CUSTOMER_CODE}"


@dataclass(frozen=True)
class Task:
    """Salesforce のタスク2 のうち、判定に使うところ。"""

    task_id: str
    key: str  # 連携キー
    subject: str
    has_contact: bool  # コンタクトが紐付いているか
    customer_id: str  # 紐付いたコンタクトのカスタマーコード


def find_tasks(
    salesforce: SalesforceBase, receipt_nos: Iterable[str], customer_ids: Iterable[str]
) -> list[Task]:
    """連携キーが受付番号で始まるか、コンタクトがお客様ID のタスクを、件名を問わず取る。"""
    # 受付番号は数字10桁。それ以外は連携キーと一致しようがない（LIKE に入れると _ などが
    # ワイルドカードとして働くので、数字10桁だけを並べる）
    # 同じ受付番号は回線工事と光テレビで 2 回来るので、1 つにまとめる（LIKE で両方取れる）
    numbers = dict.fromkeys(no for no in receipt_nos if re.fullmatch(r"\d{10}", no))
    conditions = [f"{TASK_KEY} LIKE '{no}%'" for no in numbers]
    customer_ids = [customer_id for customer_id in customer_ids if customer_id]
    if customer_ids:
        conditions.append(f"{TASK_CUSTOMER_CODE} IN ({soql_list(customer_ids)})")
    if not conditions:
        return []
    rows = salesforce.query_rows(f"""
SELECT Id, {TASK_KEY}, {TASK_SUBJECT}, {TASK_CONTACT}, {TASK_CUSTOMER_CODE}
FROM {TASK_OBJECT}
WHERE {" OR ".join(conditions)}
""")
    return [
        Task(
            task_id=str(row["Id"]),
            key=str(row.get(TASK_KEY, "")).strip(),
            subject=normalize(row.get(TASK_SUBJECT)),
            has_contact=bool(row.get(TASK_CONTACT)),
            customer_id=normalize(row.get(TASK_CUSTOMER_CODE)),
        )
        for row in rows
    ]


def find_contacts(salesforce: SalesforceBase, customer_ids: Iterable[str]) -> dict[str, list[str]]:
    """お客様ID（コンタクトのカスタマーコード）ごとの、コンタクトの Id を取る。"""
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


def soql_list(values: list[str]) -> str:
    """値を SOQL の IN に並べる形（'A', 'B'）にする（\\ と ' はエスケープする）。"""
    escaped = (value.replace("\\", "\\\\").replace("'", "\\'") for value in dict.fromkeys(values))
    return ", ".join(f"'{value}'" for value in escaped)
