"""Salesforce のタスク2・コンタクトを取る。API 名は ``src/salesforce.py`` にある。"""

from collections.abc import Iterable
from dataclasses import dataclass
from itertools import batched

from comken.core.text import normalize
from comken.toolbox.salesforce.client import SalesforceBase

from src.create.access import OLD_KEY
from src.create.blocking import BLOCKING_RULES, BlockingRule
from src.salesforce import Contact, Task2, soql_list

# 1 回の SOQL に並べる連携キー・お客様ID の数。500 件を 1 回に並べると URL が長すぎて
# 断られることがある
IN_BATCH_SIZE = 200


def task_fields(rules: list[BlockingRule]) -> list[str]:
    """タスク2 から取る項目。作らない条件の表（src/create/blocking.py）に書いた項目も足す。"""
    fields = [
        "Id",
        Task2.LINK_KEY,
        Task2.SUBJECT,
        Task2.STATUS,
        Task2.CONTACT,
        Task2.CUSTOMER_CODE,
    ]
    # 同じ項目を 2 回書くと SOQL が断られるので、順番を保ったまま重複を除く
    return list(dict.fromkeys(fields + [name for rule in rules for name in rule.contains]))


# 取る項目。SOQL の SELECT にも、Excel から読むときに要る見出しにも、この一覧を使う
# （足すのはここだけ。src/create/excel_source.py も同じ一覧を見る）
TASK_FIELDS = task_fields(BLOCKING_RULES)
CONTACT_FIELDS = ["Id", Contact.CUSTOMER_CODE]


@dataclass(frozen=True)
class Task:
    """Salesforce のタスク2 のうち、判定に使うところ。"""

    task_id: str
    key: str  # 連携キー
    subject: str
    status: str  # タスクの状況（対応中・未着手など）
    has_contact: bool  # コンタクトが紐付いているか
    customer_id: str  # タスクのカスタマーコード
    fields: dict[str, str]  # 取った項目の API 名 → 値（作らない条件の表で使う）


def find_tasks(
    salesforce: SalesforceBase,
    link_keys: Iterable[str],
    customer_ids: list[str],
    *,
    created_days: int,
) -> list[Task]:
    """案件ごとの判定に使うタスクを、件名を問わず取る。

    連携キーが同じタスクと、連携キーが旧連携キーか空で、カスタマーコードがお客様ID のタスク。
    見るのは、作成日が ``created_days`` 日前から今日までのタスクだけ（config.ini の
    [SALESFORCE] TASK_CREATED_DAYS）。``customer_ids`` は空でないお客様ID
    （空を除くのは呼ぶ側で 1 回だけ）。
    """
    # SOQL は URL に載るので、IN_BATCH_SIZE 個ずつに分けて聞く（長すぎると断られる）
    where_clauses = [
        f"{Task2.LINK_KEY} IN ({soql_list(list(batch))})"
        for batch in batched(dict.fromkeys(link_keys), IN_BATCH_SIZE, strict=False)
    ]
    # 連携キーで案件が分からないタスクは、カスタマーコードで探す。旧連携キーは昔のタスク、
    # 空は連携キーを持たないレコードタイプのタスク（住所確認など）
    where_clauses += [
        f"({Task2.LINK_KEY} = '{OLD_KEY}' OR {Task2.LINK_KEY} = null)"
        f" AND {Task2.CUSTOMER_CODE} IN ({soql_list(list(batch))})"
        for batch in batched(customer_ids, IN_BATCH_SIZE, strict=False)
    ]
    # 連携キーとお客様ID の両方で当たったタスクは 1 つにまとめる（Id → 行）
    rows: dict[str, dict] = {}
    for where in where_clauses:
        for row in salesforce.query(f"""
SELECT {", ".join(TASK_FIELDS)}
FROM {Task2.OBJECT}
WHERE {Task2.CREATED_DATE} = LAST_N_DAYS:{created_days} AND ({where})
"""):
            rows[str(row["Id"])] = row
    return [
        Task(
            task_id=str(row["Id"]),
            key=str(row.get(Task2.LINK_KEY, "")).strip(),
            subject=normalize(row.get(Task2.SUBJECT)),
            status=normalize(row.get(Task2.STATUS)),
            has_contact=bool(row.get(Task2.CONTACT)),
            customer_id=normalize(row.get(Task2.CUSTOMER_CODE)),
            fields={name: normalize(row.get(name)) for name in TASK_FIELDS},
        )
        for row in rows.values()
    ]


def find_contacts(salesforce: SalesforceBase, customer_ids: list[str]) -> dict[str, list[str]]:
    """お客様ID（空でないもの）ごとの、コンタクトの Id を取る。"""
    # お客様ID → コンタクトの Id の一覧。2 件以上あるお客様も見分けられるよう、一覧で持つ
    contacts: dict[str, list[str]] = {}
    # URL が長すぎないよう、IN_BATCH_SIZE 個ずつに分けて聞く
    for batch in batched(customer_ids, IN_BATCH_SIZE, strict=False):
        for row in salesforce.query(f"""
SELECT {", ".join(CONTACT_FIELDS)}
FROM {Contact.OBJECT}
WHERE {Contact.CUSTOMER_CODE} IN ({soql_list(list(batch))})
"""):
            code = normalize(row.get(Contact.CUSTOMER_CODE))
            contacts.setdefault(code, []).append(str(row["Id"]))
    return contacts
