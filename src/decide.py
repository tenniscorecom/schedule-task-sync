"""案件 1 件に、日程調整依頼タスクを作るかどうかを決める（README の「判定」の表と同じ順）。

電話コンサルが対応中か未着手のお客様には、日程調整依頼のタスクを作らない。
"""

from typing import NamedTuple

from src.access import Job, Masters
from src.constants import (
    CONSULT_ACTIVE_STATUSES,
    CONSULT_SUBJECT,
    INVALID_KEYS,
    SCHEDULE_SUBJECT,
    SUBJECT_WORDS,
)
from src.salesforce import Task


class Outcome:
    """判定を大きく分けたもの。結果の CSV の「結果」列と、ログの件数。"""

    CREATED = "成功済み"  # 作った
    REJECTED = "失敗"  # Salesforce に断られた。理由は Salesforce が返した文
    UNKNOWN = "結果不明"  # 送ったが返事が無い。次の実行で連携キーから分かる
    NOT_SENT = "未送信"  # 作る案件だが、送っていない（dry-run・途中で止まった）
    NOT_JUDGED = "未判定"  # 判定の前に止まった
    NOT_NEEDED = "作成不要"  # タスクがもうある・作らない決まり
    NEEDS_CHECK = "要確認"  # 作りたいが作れない。人が確かめて直す


class Status:
    """案件ごとの判定。結果の CSV の「理由」列の先頭に出る。"""

    NOT_JUDGED = "判定の前に止まった"
    UNKNOWN_RECEIPT_KIND = "受付区分の番号が分からない"
    MATCHED_BY_KEY = "作成済み（連携キー）"
    KEY_WITHOUT_CONTACT = "要確認（連携キーのタスクにコンタクトが無い）"
    MATCHED_BY_CUSTOMER = "作成済み（お客様ID）"
    UNCLEAR_SUBJECT = "要確認（件名から回線か光テレビか分からない）"
    CONSULT_ACTIVE = "電話コンサルのタスクが対応中か未着手"
    DISABLED = "マスタで無効"
    EXCLUDED = "対象外の条件"
    NO_CONTACT = "コンタクトが無い"
    MANY_CONTACTS = "コンタクトが複数ある"
    NO_MASTER = "マスタに無い"
    SAME_KEY = "同じ連携キーの案件がほかにある"
    TO_CREATE = "作成対象"
    CREATED = "作成した"
    REJECTED = "Salesforce に断られた"
    UNKNOWN = "送ったが返事が無い（作れたか不明）"


# 判定ごとの、CSV の「結果」列。判定を足したら、ここにも足す
OUTCOMES = {
    Status.NOT_JUDGED: Outcome.NOT_JUDGED,
    Status.UNKNOWN_RECEIPT_KIND: Outcome.NEEDS_CHECK,
    Status.MATCHED_BY_KEY: Outcome.NOT_NEEDED,
    Status.KEY_WITHOUT_CONTACT: Outcome.NEEDS_CHECK,
    Status.MATCHED_BY_CUSTOMER: Outcome.NOT_NEEDED,
    Status.UNCLEAR_SUBJECT: Outcome.NEEDS_CHECK,
    Status.CONSULT_ACTIVE: Outcome.NOT_NEEDED,
    Status.DISABLED: Outcome.NOT_NEEDED,
    Status.EXCLUDED: Outcome.NOT_NEEDED,
    Status.NO_CONTACT: Outcome.NEEDS_CHECK,
    Status.MANY_CONTACTS: Outcome.NEEDS_CHECK,
    Status.NO_MASTER: Outcome.NEEDS_CHECK,
    Status.SAME_KEY: Outcome.NOT_NEEDED,
    Status.TO_CREATE: Outcome.NOT_SENT,
    Status.CREATED: Outcome.CREATED,
    Status.REJECTED: Outcome.REJECTED,
    Status.UNKNOWN: Outcome.UNKNOWN,
}


class Decision(NamedTuple):
    """判定と、その詳しい理由。"""

    status: str
    reason: str = ""
    task_id: str = ""  # 見つかったタスク
    contact_id: str = ""  # タスクを作るときに紐付けるコンタクト


def exclusion_reason(job: Job) -> str:
    """Python 側の条件で対象外にする理由を返す。対象なら空文字。

    TODO: 条件があれば社内で書く。今は全部を対象にする。返した文が、そのまま CSV の「理由」に出る。
    """
    return ""


def decide(
    job: Job, tasks: list[Task], contacts: dict[str, list[str]], masters: Masters
) -> Decision:
    """案件 1 件を判定する。

    タスクがもうあるかを、有効・無効などの条件より先に調べる。逆にすると「もうあるから
    作らなかった」と「条件で外したから作らなかった」を見分けられない。

    電話コンサルのタスクが対応中か未着手のときも、マスタで無効などより先に止めて、
    日程調整依頼のタスクを作らない。
    """
    # ── 1. 連携キーを作れない案件 ──
    # 受付区分の文言が登録されていないと、11 桁目を決められない
    if not job.link_key:
        return Decision(Status.UNKNOWN_RECEIPT_KIND, f"受付区分が「{job.receipt_kind or '空欄'}」")

    # ── 2・3. タスクがもうある案件 ──
    if found := _find_existing(job, tasks):
        return found

    # ── 4. 電話コンサルが対応中か未着手のタスクがある案件 ──
    if found := _find_consult_task(job, tasks):
        return found

    # ── 5・6. タスクは無いが、作らない決まりの案件 ──
    if job.contractor in masters.disabled_contractors:
        return Decision(Status.DISABLED, f"工事委託会社「{job.contractor}」が無効")
    if reason := exclusion_reason(job):
        return Decision(Status.EXCLUDED, reason)

    # ── 7・8. 紐付けるコンタクトを決められない案件 ──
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


def _find_consult_task(job: Job, tasks: list[Task]) -> Decision | None:
    """電話コンサルが対応中か未着手のタスクがあれば、その判定を返す。

    電話コンサルが動いている間はアポを受け付けないため、日程調整依頼は作らない。
    連携キーは見ない（電話コンサルのタスクの連携キーに何が入っているか分からないため）。
    """
    # お客様ID が空だと、どのタスクがこのお客様のものか分からないので、ここでは止めない
    if not job.customer_id:
        return None
    for task in tasks:
        if task.customer_id != job.customer_id:
            continue
        if CONSULT_SUBJECT not in task.subject:
            continue
        if task.status not in CONSULT_ACTIVE_STATUSES:
            continue
        return Decision(
            Status.CONSULT_ACTIVE,
            f"件名「{task.subject}」・状況「{task.status}」",
            task_id=task.task_id,
        )
    # 電話コンサルのタスクは見つからなかった
    return None
