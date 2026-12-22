"""Salesforce のタスク2・コンタクトを取る。API 名は、このファイルの先頭にある。"""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import batched

from comken.core.text import normalize
from comken.toolbox.salesforce.client import SalesforceBase

# ━━ Salesforce の API 名 ━━
TASK_OBJECT = "Task2__c"
TASK_SUBJECT = "Subject__c"
TASK_KEY = "LinkKey__c"  # 連携キー
TASK_CONTACT = "Contact__c"
TASK_BODY = "Body__c"
TASK_WORK_COMPANY = "WorkCompany__c"
TASK_OWNER = "OwnerId"
# タスクの状況（対応中・未着手など）。社内で確かめた名前（2026-12-21）
TASK_STATUS = "Status__c"
TASK_CREATED = "CreatedDate"  # 作成日時
CONTACT_CUSTOMER_CODE = "CustomerCode__c"
# タスクから紐付いたコンタクトのカスタマーコードをたどる名前（参照項目の __c を __r にする）
TASK_CUSTOMER_CODE = f"{TASK_CONTACT.removesuffix('__c')}__r.{CONTACT_CUSTOMER_CODE}"

# 1 回の SOQL に並べる受付番号・お客様ID の数。500 件を 1 回に並べると URL が長すぎて
# 断られることがある
LIKE_BATCH_SIZE = 200


@dataclass(frozen=True)
class Task:
    """Salesforce のタスク2 のうち、判定に使うところ。"""

    task_id: str
    key: str  # 連携キー
    subject: str
    status: str  # タスクの状況（対応中・未着手など）
    has_contact: bool  # コンタクトが紐付いているか
    customer_id: str  # 紐付いたコンタクトのカスタマーコード


def find_tasks(
    salesforce: SalesforceBase,
    receipt_nos: Iterable[str],
    customer_ids: list[str],
    *,
    created_days: int,
) -> list[Task]:
    """連携キーが受付番号で始まるか、コンタクトがお客様ID のタスクを、件名を問わず取る。

    見るのは、作成日が ``created_days`` 日前から今日までのタスクだけ（config.ini の
    [SALESFORCE] TASK_CREATED_DAYS）。``customer_ids`` は空でないお客様ID
    （空を除くのは呼ぶ側で 1 回だけ）。
    """
    # 受付番号は数字10桁（それ以外の案件は decide で要確認にして作らない）。LIKE に入れると _ などが
    # ワイルドカードとして働くので、数字10桁だけを並べる）
    # 同じ受付番号は回線工事と光テレビで 2 回来るので、1 つにまとめる（LIKE で両方取れる）
    numbers = dict.fromkeys(no for no in receipt_nos if re.fullmatch(r"\d{10}", no))
    # SOQL は URL に載るので、LIKE は LIKE_BATCH_SIZE 個ずつに分けて聞く（長すぎると断られる）
    where_clauses = [
        " OR ".join(f"{TASK_KEY} LIKE '{no}%'" for no in batch)
        for batch in batched(numbers, LIKE_BATCH_SIZE, strict=False)
    ]
    # 連携キーが使えないタスクのために、お客様ID でも探す
    where_clauses += [
        f"{TASK_CUSTOMER_CODE} IN ({soql_list(list(batch))})"
        for batch in batched(customer_ids, LIKE_BATCH_SIZE, strict=False)
    ]
    # 連携キーとお客様ID の両方で当たったタスクは 1 つにまとめる（Id → 行）
    rows: dict[str, dict] = {}
    for where in where_clauses:
        for row in salesforce.query_rows(f"""
SELECT Id, {TASK_KEY}, {TASK_SUBJECT}, {TASK_STATUS}, {TASK_CONTACT}, {TASK_CUSTOMER_CODE}
FROM {TASK_OBJECT}
WHERE {TASK_CREATED} = LAST_N_DAYS:{created_days} AND ({where})
"""):
            rows[str(row["Id"])] = row
    return [
        Task(
            task_id=str(row["Id"]),
            key=str(row.get(TASK_KEY, "")).strip(),
            subject=normalize(row.get(TASK_SUBJECT)),
            status=normalize(row.get(TASK_STATUS)),
            has_contact=bool(row.get(TASK_CONTACT)),
            customer_id=normalize(row.get(TASK_CUSTOMER_CODE)),
        )
        for row in rows.values()
    ]


def find_contacts(salesforce: SalesforceBase, customer_ids: list[str]) -> dict[str, list[str]]:
    """お客様ID（空でないもの）ごとの、コンタクトの Id を取る。"""
    # お客様ID → コンタクトの Id の一覧。2 件以上あるお客様も見分けられるよう、一覧で持つ
    contacts: dict[str, list[str]] = {}
    # URL が長すぎないよう、LIKE_BATCH_SIZE 個ずつに分けて聞く
    for batch in batched(customer_ids, LIKE_BATCH_SIZE, strict=False):
        for row in salesforce.query_rows(f"""
SELECT Id, {CONTACT_CUSTOMER_CODE}
FROM Contact
WHERE {CONTACT_CUSTOMER_CODE} IN ({soql_list(list(batch))})
"""):
            code = normalize(row.get(CONTACT_CUSTOMER_CODE))
            contacts.setdefault(code, []).append(str(row["Id"]))
    return contacts


def soql_list(values: list[str]) -> str:
    """値を SOQL の IN に並べる形（'A', 'B'）にする（\\ と ' はエスケープする）。"""
    # dict.fromkeys で、順番を保ったまま重複を除く
    escaped = (value.replace("\\", "\\\\").replace("'", "\\'") for value in dict.fromkeys(values))
    return ", ".join(f"'{value}'" for value in escaped)
