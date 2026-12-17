"""案件 1 件に、日程調整依頼タスクを作るかどうかを決める（README の「判定」の表と同じ順）。"""

from typing import NamedTuple

from src.access import Job, Masters
from src.constants import INVALID_KEYS, SCHEDULE_SUBJECT, SUBJECT_WORDS
from src.salesforce import Task


class Outcome:
    """判定を大きく分けたもの。結果のリストの「結果」列。"""

    CREATED = "作った"
    TO_CREATE = "まだ作っていない"
    NOT_NEEDED = "作らなかった"  # 作る必要が無い・作らない決まり
    FAILED = "作れなかった"  # 作りたいが作れない。人が確かめて直す


class Status:
    """案件ごとの判定。"""

    UNKNOWN_RECEIPT_KIND = "受付区分の番号が分からない"
    MATCHED_BY_KEY = "作成済み（連携キー）"
    KEY_WITHOUT_CONTACT = "要確認（連携キーのタスクにコンタクトが無い）"
    MATCHED_BY_CUSTOMER = "作成済み（お客様ID）"
    UNCLEAR_SUBJECT = "要確認（件名から回線か光テレビか分からない）"
    DISABLED = "マスタで無効"
    EXCLUDED = "対象外の条件"
    NO_CONTACT = "コンタクトが無い"
    MANY_CONTACTS = "コンタクトが複数ある"
    NO_MASTER = "マスタに無い"
    SAME_KEY = "同じ連携キーの案件がほかにある"
    TO_CREATE = "作成対象"
    CREATED = "作成した"
    REJECTED = "Salesforce に断られた"
    INTERRUPTED = "途中で止まった（作れたか不明）"


# 判定ごとの、リストの「結果」列。判定を足したら、ここにも足す
OUTCOMES = {
    Status.UNKNOWN_RECEIPT_KIND: Outcome.FAILED,
    Status.MATCHED_BY_KEY: Outcome.NOT_NEEDED,
    Status.KEY_WITHOUT_CONTACT: Outcome.FAILED,
    Status.MATCHED_BY_CUSTOMER: Outcome.NOT_NEEDED,
    Status.UNCLEAR_SUBJECT: Outcome.FAILED,
    Status.DISABLED: Outcome.NOT_NEEDED,
    Status.EXCLUDED: Outcome.NOT_NEEDED,
    Status.NO_CONTACT: Outcome.FAILED,
    Status.MANY_CONTACTS: Outcome.FAILED,
    Status.NO_MASTER: Outcome.FAILED,
    Status.SAME_KEY: Outcome.NOT_NEEDED,
    Status.TO_CREATE: Outcome.TO_CREATE,
    Status.CREATED: Outcome.CREATED,
    Status.REJECTED: Outcome.FAILED,
    Status.INTERRUPTED: Outcome.FAILED,
}


class Decision(NamedTuple):
    """判定と、その詳しい理由。"""

    status: str
    reason: str = ""
    task_id: str = ""  # 見つかったタスク
    contact_id: str = ""  # タスクを作るときに紐付けるコンタクト


def exclusion_reason(job: Job) -> str:
    """Python 側の条件で対象外にする理由を返す。対象なら空文字。

    TODO: 条件があれば社内で書く。今は全部を対象にする。返した文が、そのままリストの「理由」に出る。
    """
    return ""


def decide(
    job: Job, tasks: list[Task], contacts: dict[str, list[str]], masters: Masters
) -> Decision:
    """案件 1 件を判定する。

    タスクがもうあるかを、有効・無効などの条件より先に調べる。逆にすると「もうあるから
    作らなかった」と「条件で外したから作らなかった」を見分けられない。
    """
    # ── 1. 連携キーを作れない案件 ──
    # 受付区分の文言が登録されていないと、11 桁目を決められない
    if not job.link_key:
        return Decision(Status.UNKNOWN_RECEIPT_KIND, f"受付区分が「{job.receipt_kind or '空欄'}」")

    # ── 2・3. タスクがもうある案件 ──
    if found := _find_existing(job, tasks):
        return found

    # ── 4・5. タスクは無いが、作らない決まりの案件 ──
    if job.contractor in masters.disabled_contractors:
        return Decision(Status.DISABLED, f"工事委託会社「{job.contractor}」が無効")
    if reason := exclusion_reason(job):
        return Decision(Status.EXCLUDED, reason)

    # ── 6・7. 紐付けるコンタクトを決められない案件 ──
    contact_ids = contacts.get(job.customer_id, [])
    if not contact_ids:
        return Decision(Status.NO_CONTACT, "" if job.customer_id else "お客様ID が空")
    if len(contact_ids) > 1:
        # どのコンタクトが申し込み顧客か決められないので、人に確かめてもらう
        return Decision(Status.MANY_CONTACTS, f"{len(contact_ids)} 件")
    # ── ここまで残った案件は作る。見つかった 1 件のコンタクトに紐付ける ──
    return Decision(Status.TO_CREATE, contact_id=contact_ids[0])


def _find_existing(job: Job, tasks: list[Task]) -> Decision | None:
    """案件のタスクがもうあれば、その判定を返す。"""
    # 取ってきたタスクのうち、件名に「日程調整依頼」があるものだけを見る
    schedule_tasks = [task for task in tasks if SCHEDULE_SUBJECT in task.subject]

    # 1. 連携キー（受付番号 + 受付区分 + 工事）が同じタスクがある
    #    （受付番号が同じでも、回線工事と光テレビは別のタスク）
    same_job = [task for task in schedule_tasks if task.key == job.link_key]
    for task in same_job:
        if task.has_contact:
            return Decision(Status.MATCHED_BY_KEY, task_id=task.task_id)
    if same_job:
        # 新しく作ると同じ案件のタスクが 2 つになるので、作らずに人に直してもらう
        return Decision(Status.KEY_WITHOUT_CONTACT, task_id=same_job[0].task_id)

    # 2. 連携キーが使えないタスクが、同じお客様のコンタクトに紐付いている
    #    （連携キーが正しく入ったタスクは別の案件のものなので数えない）
    customer_tasks = [
        task
        for task in schedule_tasks
        if job.customer_id and task.key in INVALID_KEYS and task.customer_id == job.customer_id
    ]
    # 件名の言葉が同じ工事なら、この案件のタスクとみなす
    for task in customer_tasks:
        if SUBJECT_WORDS[job.work_type] in task.subject:
            return Decision(Status.MATCHED_BY_CUSTOMER, task_id=task.task_id)
    # 件名に「回線」も「光テレビ」も無いタスク
    for task in customer_tasks:
        if not any(word in task.subject for word in SUBJECT_WORDS.values()):
            # この案件のタスクかもしれないので、作らずに人に確かめてもらう
            return Decision(Status.UNCLEAR_SUBJECT, f"件名「{task.subject}」", task.task_id)
    # この案件のタスクは見つからなかった
    return None
