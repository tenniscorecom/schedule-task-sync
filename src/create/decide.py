"""案件 1 件に、日程調整依頼タスクを作るかどうかを決める（README の「判定」の表と同じ順）。

先に片付けるタスク（電話コンサル・住所確認など）が動いている案件には、
日程調整依頼のタスクを作らない。
"""

import re
from typing import NamedTuple

from comken.core.text import normalize

from src.create.access import OLD_KEY, Job
from src.create.blocking import BLOCKING_RULES, BlockingRule
from src.create.find_tasks import Task
from src.result import Outcome
from src.text import fill


class Subjects(NamedTuple):
    """件名の言葉（config.ini の [SUBJECT]）。今あるタスクを見分けるのにも、作る件名にも使う。"""

    schedule: str  # 日程調整依頼のタスクの件名にある言葉
    words: dict[str, str]  # 工事 → 件名でどちらの工事かを見分ける言葉（回線・光テレビ）
    new_format: str  # 作るタスクの件名。{日程調整} と {工事} が上の言葉になる

    def new_subject(self, work_type: str) -> str:
        """作るタスクの件名（例: ■【先行アポ現調省略不可】日程調整依頼(Typec_回線_ホーム)）。"""
        return fill(
            self.new_format,
            "[SUBJECT] NEW",
            日程調整=self.schedule,
            工事=self.words[work_type],
        )


class Status:
    """案件ごとの判定。結果の CSV の「理由」列の先頭に出る。"""

    NOT_JUDGED = "判定の前に止まった"
    BAD_RECEIPT_NO = "受付番号が数字 10 桁でない"
    MATCHED_BY_KEY = "作成済み（連携キー）"
    KEY_WITHOUT_CONTACT = "要確認（連携キーのタスクにコンタクトが無い）"
    MATCHED_BY_CUSTOMER = "作成済み（旧連携キー）"
    UNCLEAR_SUBJECT = "要確認（件名から回線か光テレビか分からない）"
    BLOCKED = "先に片付けるタスクがある"
    CONFLICT = "要確認（Access のクエリで、同じ案件の値が食い違う）"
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
    Status.BAD_RECEIPT_NO: Outcome.NEEDS_CHECK,
    Status.MATCHED_BY_KEY: Outcome.NOT_NEEDED,
    Status.KEY_WITHOUT_CONTACT: Outcome.NEEDS_CHECK,
    Status.MATCHED_BY_CUSTOMER: Outcome.NOT_NEEDED,
    Status.UNCLEAR_SUBJECT: Outcome.NEEDS_CHECK,
    Status.BLOCKED: Outcome.NOT_NEEDED,
    Status.CONFLICT: Outcome.NEEDS_CHECK,
    Status.DISABLED: Outcome.NOT_NEEDED,
    Status.EXCLUDED: Outcome.NOT_NEEDED,
    Status.NO_CONTACT: Outcome.NEEDS_CHECK,
    Status.MANY_CONTACTS: Outcome.NEEDS_CHECK,
    Status.NO_MASTER: Outcome.NEEDS_CHECK,
    Status.SAME_KEY: Outcome.NOT_NEEDED,
    Status.TO_CREATE: Outcome.NOT_SENT,
    Status.CREATED: Outcome.SUCCEEDED,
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
    """作らない案件なら、その理由を返す。作る案件なら空文字。

    返した文が、そのまま CSV の「理由」に出る（結果は「作成不要」）。今は全部の案件を作る。
    タスクがもうある・先に片付けるタスクがある・マスタで無効、を調べた後に呼ぶ。

    条件を足すときは、下のサンプルの # を外して、言葉を直す。使える値は Job の項目
    （src/create/access.py。受付番号・工事・お客様ID・工事委託会社・施工担当班・管轄支店など）。
    Access のクエリの WHERE で外しても作らないが、その案件は CSV に出ない。外したことを
    CSV に残したいときは、ここに書く。

    ━━ サンプル ━━

    1. 工事委託会社で外す
        if job.contractor in ["委託X", "委託Y"]:
            return f"工事委託会社「{job.contractor}」はタスクを作らない"

    2. 光テレビだけ外す（回線工事は作る）
        if job.work_type == TV_WORK:   # 先頭で from src.create.access import TV_WORK
            return "光テレビはタスクを作らない"

    3. 管轄支店と施工担当班の組み合わせで外す
        if job.branch == "支店1" and job.team.startswith("協力会社"):
            return f"支店1 の協力会社の班（{job.team}）は、支店が手で作る"

    4. 試験用の受付番号を外す
        if job.receipt_no.startswith("99"):
            return "試験用の受付番号"
    """
    return ""


def decide(
    job: Job,
    tasks: list[Task],
    contacts: dict[str, list[str]],
    subjects: Subjects,
) -> Decision:
    """案件 1 件を判定する。

    タスクがもうあるかを、有効・無効などの条件より先に調べる。逆にすると「もうあるから
    作らなかった」と「条件で外したから作らなかった」を見分けられない。

    先に片付けるタスクが動いているときも、マスタで無効などより先に止めて、
    日程調整依頼のタスクを作らない。

    もうあるかを見るのは、連携キーが同じタスクと、旧連携キーでタスクのカスタマーコードが
    お客様ID のタスク（連携キーに別の案件の番号が入っているタスクは、別の案件のもの）。
    先に片付けるタスクは、連携キーを問わず、お客様ID が同じタスクを全部見る
    （電話コンサルや住所確認は、連携キーが空・別の案件の番号・旧連携キーのどれもある）。
    """
    # ── 1. 連携キーを作れない案件 ──
    # 連携キーは受付番号 10 桁で始まる。桁が違うと、作ったタスクを次の実行で見つけられず
    # （連携キーの桁がずれる）、毎回作ってしまう
    if not re.fullmatch(r"\d{10}", job.receipt_no):
        return Decision(Status.BAD_RECEIPT_NO, f"受付番号が「{job.receipt_no or '空欄'}」")

    # この案件のタスク: 連携キーが同じもの
    key_tasks = [task for task in tasks if task.key == job.link_key]
    # タスクのカスタマーコードがこのお客様ID のもの。お客様ID が空なら、
    # どれがこのお客様のものか分からないので無しとする
    customer_tasks = (
        [task for task in tasks if task.customer_id == job.customer_id] if job.customer_id else []
    )
    old_key_tasks = [task for task in customer_tasks if task.key == OLD_KEY]

    # ── 2・3. タスクがもうある案件 ──
    if found := _find_existing(job, key_tasks, old_key_tasks, subjects):
        return found

    # ── 4. 先に片付けるタスクが動いている案件 ──
    # 連携キーが同じタスクと、お客様のタスク全部（両方に入るタスクは 1 回だけ見る）
    same_customer = {task.task_id: task for task in key_tasks + customer_tasks}
    if found := _find_blocking_task(list(same_customer.values())):
        return found

    # ── 5. Access のクエリで、同じ案件の値が食い違う案件 ──
    # どの値で作ればよいか決められない（マスタに同じキーが 2 行あるなど）
    if job.conflict:
        return Decision(Status.CONFLICT, f"列: {job.conflict}")

    # ── 6・7. タスクは無いが、作らない決まりの案件 ──
    # マスタに無い（None）は、ここでは止めず、中身を組み立てるときに「マスタに無い」にする
    if job.enabled is False:
        return Decision(Status.DISABLED, f"工事委託会社「{job.contractor}」が無効")
    if reason := exclusion_reason(job):
        return Decision(Status.EXCLUDED, reason)

    # ── 8・9. 紐付けるコンタクトを決められない案件 ──
    contact_ids = contacts.get(job.customer_id, [])
    if not contact_ids:
        return Decision(Status.NO_CONTACT, "" if job.customer_id else "お客様ID が空")
    if len(contact_ids) > 1:
        # どのコンタクトが申し込み顧客か決められないので、人に確かめてもらう
        return Decision(Status.MANY_CONTACTS, f"{len(contact_ids)} 件")
    # ── ここまで残った案件は作る。見つかった 1 件のコンタクトに紐付ける ──
    return Decision(Status.TO_CREATE, contact_id=contact_ids[0])


def _find_existing(
    job: Job, key_tasks: list[Task], old_key_tasks: list[Task], subjects: Subjects
) -> Decision | None:
    """案件のタスクがもうあれば、その判定を返す。"""
    # 1. 連携キー（受付番号 + 0 + 工事）が同じ、日程調整依頼のタスクがある
    #    （受付番号が同じでも、回線工事と光テレビは別のタスク）
    same_job = [task for task in key_tasks if subjects.schedule in task.subject]
    for task in same_job:
        if task.has_contact:
            return Decision(Status.MATCHED_BY_KEY, task_id=task.task_id)
    if same_job:
        # 新しく作ると同じ案件のタスクが 2 つになるので、作らずに人に直してもらう
        return Decision(Status.KEY_WITHOUT_CONTACT, task_id=same_job[0].task_id)

    # 2. 旧連携キーの日程調整依頼のタスクが、同じお客様ID にある
    unlinked = [task for task in old_key_tasks if subjects.schedule in task.subject]
    # 件名の言葉が同じ工事なら、この案件のタスクとみなす
    for task in unlinked:
        if subjects.words[job.work_type] in task.subject:
            return Decision(Status.MATCHED_BY_CUSTOMER, task_id=task.task_id)
    # 件名に「回線」も「光テレビ」も無いタスク
    for task in unlinked:
        if not any(word in task.subject for word in subjects.words.values()):
            # この案件のタスクかもしれないので、作らずに人に確かめてもらう
            return Decision(Status.UNCLEAR_SUBJECT, f"件名「{task.subject}」", task.task_id)
    # この案件のタスクは見つからなかった
    return None


def _find_blocking_task(tasks: list[Task]) -> Decision | None:
    """渡したタスクに、先に片付けるタスクがあれば、その判定を返す。

    条件は src/create/blocking.py の表にある。
    """
    for task in tasks:
        for rule in BLOCKING_RULES:
            if (found := _match_rule(rule, task)) is not None:
                reason = "・".join([f"件名「{task.subject}」", f"状況「{task.status}」", *found])
                return Decision(Status.BLOCKED, reason, task.task_id)
    # 先に片付けるタスクは見つからなかった
    return None


def _match_rule(rule: BlockingRule, task: Task) -> list[str] | None:
    """タスクが表の 1 行に当たれば、項目で見つけた言葉の説明（無ければ空の一覧）を返す。

    当たらなければ None。
    """
    if task.status not in [normalize(status) for status in rule.statuses]:
        return None
    if rule.subject and _find_word(rule.subject, task.subject) is None:
        return None
    found = []
    for name, words in rule.contains.items():
        word = _find_word(words, task.fields[name])
        if word is None:
            return None
        # 件名だけでは理由が分からないので、どの項目のどの言葉に当たったかを残す
        found.append(f"{name} に「{word}」")
    return found


def _find_word(words: list[str], text: str) -> str | None:
    """文の中にある最初の言葉（全角・半角の違いは問わない）。無ければ None。"""
    return next((word for word in words if normalize(word) in text), None)
