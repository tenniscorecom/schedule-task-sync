"""Salesforce のタスク2・コンタクトを取る。API 名は、このファイルの先頭にある。"""

from collections.abc import Iterable
from dataclasses import dataclass
from itertools import batched

from comken.core.text import normalize
from comken.toolbox.salesforce.client import SalesforceBase

from src.access import OLD_KEY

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
# 作るタスクだけに入れる項目
TASK_PRIORITY = "Priority__c"  # プライオリティ
TASK_APPOINT_STATUS = "AppointStatus__c"  # アポイントステータス
TASK_WORK_CONTENTS = "WorkContents__c"  # 作業内容
TASK_RECORD_TYPE = "RecordTypeId"  # レコードタイプ
# カスタマーコード（お客様ID）。タスク2 とコンタクトの両方に、同じ名前の項目がある。
# タスクのお客様ID はタスク自身のこの項目で見る（紐付いたコンタクトの値は使わない）
CUSTOMER_CODE = "CustomerCode__c"

# 1 回の SOQL に並べる連携キー・お客様ID の数。500 件を 1 回に並べると URL が長すぎて
# 断られることがある
IN_BATCH_SIZE = 200


@dataclass(frozen=True)
class Task:
    """Salesforce のタスク2 のうち、判定に使うところ。"""

    task_id: str
    key: str  # 連携キー
    subject: str
    status: str  # タスクの状況（対応中・未着手など）
    has_contact: bool  # コンタクトが紐付いているか
    customer_id: str  # タスクのカスタマーコード


def find_tasks(
    salesforce: SalesforceBase,
    link_keys: Iterable[str],
    customer_ids: list[str],
    *,
    created_days: int,
) -> list[Task]:
    """連携キーが同じタスクと、旧連携キーでカスタマーコードがお客様ID のタスクを、件名を問わず取る。

    見るのは、作成日が ``created_days`` 日前から今日までのタスクだけ（config.ini の
    [SALESFORCE] TASK_CREATED_DAYS）。``customer_ids`` は空でないお客様ID
    （空を除くのは呼ぶ側で 1 回だけ）。
    """
    # SOQL は URL に載るので、IN_BATCH_SIZE 個ずつに分けて聞く（長すぎると断られる）
    where_clauses = [
        f"{TASK_KEY} IN ({soql_list(list(batch))})"
        for batch in batched(dict.fromkeys(link_keys), IN_BATCH_SIZE, strict=False)
    ]
    # 連携キーを入れられなかった昔のタスクは、旧連携キーとカスタマーコードで探す
    where_clauses += [
        f"{TASK_KEY} = '{OLD_KEY}' AND {CUSTOMER_CODE} IN ({soql_list(list(batch))})"
        for batch in batched(customer_ids, IN_BATCH_SIZE, strict=False)
    ]
    # 連携キーとお客様ID の両方で当たったタスクは 1 つにまとめる（Id → 行）
    rows: dict[str, dict] = {}
    for where in where_clauses:
        for row in salesforce.query_rows(f"""
SELECT Id, {TASK_KEY}, {TASK_SUBJECT}, {TASK_STATUS}, {TASK_CONTACT}, {CUSTOMER_CODE}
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
            customer_id=normalize(row.get(CUSTOMER_CODE)),
        )
        for row in rows.values()
    ]


def find_contacts(salesforce: SalesforceBase, customer_ids: list[str]) -> dict[str, list[str]]:
    """お客様ID（空でないもの）ごとの、コンタクトの Id を取る。"""
    # お客様ID → コンタクトの Id の一覧。2 件以上あるお客様も見分けられるよう、一覧で持つ
    contacts: dict[str, list[str]] = {}
    # URL が長すぎないよう、IN_BATCH_SIZE 個ずつに分けて聞く
    for batch in batched(customer_ids, IN_BATCH_SIZE, strict=False):
        for row in salesforce.query_rows(f"""
SELECT Id, {CUSTOMER_CODE}
FROM Contact
WHERE {CUSTOMER_CODE} IN ({soql_list(list(batch))})
"""):
            code = normalize(row.get(CUSTOMER_CODE))
            contacts.setdefault(code, []).append(str(row["Id"]))
    return contacts


def soql_list(values: list[str]) -> str:
    """値を SOQL の IN に並べる形（'A', 'B'）にする（\\ と ' はエスケープする）。"""
    # dict.fromkeys で、順番を保ったまま重複を除く
    escaped = (value.replace("\\", "\\\\").replace("'", "\\'") for value in dict.fromkeys(values))
    return ", ".join(f"'{value}'" for value in escaped)
