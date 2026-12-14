"""受付 1 件に、日程調整依頼タスクを作るかどうかを決める（README の「判定」の表と同じ順）。"""

from src.access import Receipt
from src.salesforce import Task

SCHEDULE_SUBJECT = "日程調整依頼"

# 連携が正しくできていないタスクに入っている連携キー。これらはお客様ID で突き合わせる
INVALID_KEYS = frozenset({"", "9" * 12, "9" * 10, "01"})


class Status:
    """受付ごとの判定。"""

    MATCHED_BY_KEY = "作成済み（連携キー）"
    KEY_WITHOUT_CONTACT = "要確認（連携キーのタスクにコンタクトが無い）"
    MATCHED_BY_CUSTOMER = "作成済み（お客様ID）"
    NO_CONTACT = "コンタクトが無い"
    MANY_CONTACTS = "コンタクトが複数ある"
    NO_MASTER = "マスタに無い"
    TO_CREATE = "作成対象（dry-run のため作っていない）"
    CREATED = "作成した"
    FAILED = "作れなかった"


# タスクがもうあって、何もしなくてよい判定
DONE_STATUSES = frozenset({Status.MATCHED_BY_KEY, Status.MATCHED_BY_CUSTOMER})
# タスクを作る・作った判定。これと DONE_STATUSES 以外は、人が確かめて直す受付
WORK_STATUSES = frozenset({Status.TO_CREATE, Status.CREATED})


def decide(receipt: Receipt, tasks: list[Task], contacts: dict[str, list[str]]) -> tuple[str, str]:
    """判定と、タスクを作るときに紐付けるコンタクトの Id を返す。"""
    schedule_tasks = [task for task in tasks if SCHEDULE_SUBJECT in task.subject]

    # 1. 連携キー（受付番号 + 受付区分 + 工事区分）が同じタスクがある
    #    （受付番号が同じでも工事区分が違えば、別のタスク）
    same_receipt = [task for task in schedule_tasks if task.key == receipt.link_key]
    if same_receipt:
        if any(task.has_contact for task in same_receipt):
            return Status.MATCHED_BY_KEY, ""
        # 新しく作ると同じ受付のタスクが 2 つになるので、作らずに人に直してもらう
        return Status.KEY_WITHOUT_CONTACT, ""

    # 2. 連携キーが使えないタスクが、同じお客様のコンタクトに紐付いている
    #    （連携キーが正しく入ったタスクは別の受付のものなので数えない）
    if receipt.customer_id and any(
        task.key in INVALID_KEYS and task.customer_id == receipt.customer_id
        for task in schedule_tasks
    ):
        return Status.MATCHED_BY_CUSTOMER, ""

    # 3. お客様ID のコンタクトが 1 件だけなら、そのコンタクトに紐付けて作る
    contact_ids = contacts.get(receipt.customer_id, [])
    if not contact_ids:
        return Status.NO_CONTACT, ""
    if len(contact_ids) > 1:
        # どのコンタクトが申し込み顧客か決められないので、人に確かめてもらう
        return Status.MANY_CONTACTS, ""
    return Status.TO_CREATE, contact_ids[0]
