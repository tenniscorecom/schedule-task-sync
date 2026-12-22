"""案件 1 件に、日程調整依頼タスクを作るかどうかを決める（README の「判定」の表と同じ順）。

電話コンサルが対応中か未着手のお客様には、日程調整依頼のタスクを作らない。
"""

import re
from typing import NamedTuple

from comken.exceptions import ComkenError

from src.access import LINE_WORK, OLD_KEY, TV_WORK, Job, Masters
from src.salesforce import Task

# 電話コンサルのタスクがこの状況なら、日程調整依頼のタスクは作らない
CONSULT_ACTIVE_STATUSES = frozenset({"対応中", "未着手"})


class Subjects(NamedTuple):
    """件名の言葉（config.ini の [SUBJECT]）。今あるタスクを見分けるのにも、作る件名にも使う。"""

    schedule: str  # 日程調整依頼のタスクの件名にある言葉
    words: dict[str, str]  # 工事 → 件名でどちらの工事かを見分ける言葉（回線・光テレビ）
    consult: str  # 電話コンサルのタスクの件名にある言葉
    new_format: str  # 作るタスクの件名。{日程調整} と {工事} が上の言葉になる

    def new_subject(self, work_type: str) -> str:
        """作るタスクの件名（例: 日程調整依頼（回線））。"""
        return self.new_format.format(日程調整=self.schedule, 工事=self.words[work_type])


def read_text_value(section: object, section_name: str, key: str) -> str:
    """config.ini の値を、文字として読む。

    値に「/」や「\\」が入ると、comken の Config はキー名に関係なくそれを「場所」とみなして
    Path にする。文字でない値（Path・一覧・真偽値）は件名や本文にそのまま入れると
    壊れた文字列になるので、止めてどのキーがどうなっているかを出す。
    """
    value = getattr(section, key)
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ComkenError(
            f"config.ini の [{section_name}] {key} が文字ではありません: {value!r}\n"
            "文字でない値（Path や一覧）は、件名や本文に壊れた文字列として入ります。\n"
            "「/」や「\\」は使えません"
            "（設定の読み込みでは場所と見なされ、値が Path になります）。\n"
            "対処: 「/」「\\」を「・」など別の文字に書き換えてください。"
        )
    # 数字だけで書かれた値は文字にそろえる（ID の読み方と同じ）
    return str(value)


def read_subjects(section: object) -> Subjects:
    """config.ini の [SUBJECT] を読む。

    作る件名に {日程調整} と {工事} が無いと、次の実行で自分の作ったタスクを見分けられず、
    同じタスクを毎回作ってしまうので止まる。
    """
    # 5 つとも文字でなければならない（/ や \ を含むと Path になる）
    values = {
        "SCHEDULE": read_text_value(section, "SUBJECT", "SCHEDULE"),
        "LINE": read_text_value(section, "SUBJECT", "LINE"),
        "TV": read_text_value(section, "SUBJECT", "TV"),
        "CONSULT": read_text_value(section, "SUBJECT", "CONSULT"),
        "NEW": read_text_value(section, "SUBJECT", "NEW"),
    }
    # 空の言葉はどの件名にも含まれるとみなされ、判定が全部「作成済み」側に倒れる
    if empty := [key for key in ("SCHEDULE", "LINE", "TV", "CONSULT") if not values[key]]:
        raise ComkenError(
            f"config.ini の [SUBJECT] {', '.join(empty)} が空です。\n"
            "対処: 件名に入っている言葉（例: 日程調整依頼）を書いてください。"
        )
    subjects = Subjects(
        schedule=values["SCHEDULE"],
        words={LINE_WORK: values["LINE"], TV_WORK: values["TV"]},
        consult=values["CONSULT"],
        new_format=values["NEW"],
    )
    if "{日程調整}" not in subjects.new_format or "{工事}" not in subjects.new_format:
        raise ComkenError(
            f"config.ini の [SUBJECT] NEW に {{日程調整}} と {{工事}} の両方が要ります: "
            f"{subjects.new_format}\n"
            "対処: 例のように「{日程調整}（{工事}）」の形で、両方を残して書いてください。"
        )
    return subjects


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
    BAD_RECEIPT_NO = "受付番号が数字 10 桁でない"
    MATCHED_BY_KEY = "作成済み（連携キー）"
    KEY_WITHOUT_CONTACT = "要確認（連携キーのタスクにコンタクトが無い）"
    MATCHED_BY_CUSTOMER = "作成済み（旧連携キー）"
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
    Status.BAD_RECEIPT_NO: Outcome.NEEDS_CHECK,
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
    job: Job,
    tasks: list[Task],
    contacts: dict[str, list[str]],
    masters: Masters,
    subjects: Subjects,
) -> Decision:
    """案件 1 件を判定する。

    タスクがもうあるかを、有効・無効などの条件より先に調べる。逆にすると「もうあるから
    作らなかった」と「条件で外したから作らなかった」を見分けられない。

    電話コンサルのタスクが対応中か未着手のときも、マスタで無効などより先に止めて、
    日程調整依頼のタスクを作らない。

    見るタスクは、連携キーが同じものと、旧連携キーでタスクのカスタマーコードがお客様ID の
    ものだけ（ほかのタスクは別の案件のもの）。
    """
    # ── 1. 連携キーを作れない案件 ──
    # 連携キーは受付番号 10 桁で始まる。桁が違うと、作ったタスクを次の実行で見つけられず
    # （連携キーの桁がずれる）、毎回作ってしまう
    if not re.fullmatch(r"\d{10}", job.receipt_no):
        return Decision(Status.BAD_RECEIPT_NO, f"受付番号が「{job.receipt_no or '空欄'}」")

    # この案件のタスク: 連携キーが同じもの
    key_tasks = [task for task in tasks if task.key == job.link_key]
    # 旧連携キーで、タスクのカスタマーコードがこのお客様ID のもの。お客様ID が空なら、
    # どれがこのお客様のものか分からないので無しとする
    old_key_tasks = (
        [task for task in tasks if task.key == OLD_KEY and task.customer_id == job.customer_id]
        if job.customer_id
        else []
    )

    # ── 2・3. タスクがもうある案件 ──
    if found := _find_existing(job, key_tasks, old_key_tasks, subjects):
        return found

    # ── 4. 電話コンサルが対応中か未着手のタスクがある案件 ──
    if found := _find_consult_task(key_tasks + old_key_tasks, subjects):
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


def _find_consult_task(tasks: list[Task], subjects: Subjects) -> Decision | None:
    """この案件のタスク（連携キーが同じか、旧連携キーで同じお客様ID）に、電話コンサルが
    対応中か未着手のものがあれば、その判定を返す。

    電話コンサルが動いている間はアポを受け付けないため、日程調整依頼は作らない。
    """
    for task in tasks:
        if subjects.consult not in task.subject or task.status not in CONSULT_ACTIVE_STATUSES:
            continue
        return Decision(
            Status.CONSULT_ACTIVE,
            f"件名「{task.subject}」・状況「{task.status}」",
            task_id=task.task_id,
        )
    # 電話コンサルのタスクは見つからなかった
    return None
