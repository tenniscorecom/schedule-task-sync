"""社内に合わせて直すところ。名前・文面・場所を変えるときは、このファイルだけを直す。

今の値は仮。上から、よく直す順に並べてある。
ここに無いのは次の 2 つだけ:

- タスクに入れる項目を増やす → ``src/new_task.py`` の ``build_task``
- 「この案件は対象外」という条件を足す → ``src/decide.py`` の ``exclusion_reason``

実行のたびに変える値（dry-run か否か・本番かサンドボックスか・案件のクエリ名）は
``config.ini`` にある。ここはめったに変わらない値だけを書く。
"""

from pathlib import Path
from typing import NamedTuple

from comken.core.files import project_dir

# ━━ 1. 動かし方 ━━

# dry-run か否か・接続先（サンドボックスか本番か）は config.ini にある。
# 実行のたびに変える値なので、コードには書かない
# 案件とマスタが入っている Access。書き方の例: Path(r"C:\作業\受付.accdb")
ACCESS_PATH: Path = project_dir() / "受付.accdb"
# 結果の CSV を書くフォルダ（無ければ作る）
OUTPUT_FOLDER: Path = project_dir() / "output"

# ━━ 2. 工事の種類と連携キー ━━
# 連携キー = 受付番号 10 桁 + 受付区分 1 桁 + 工事 1 桁

# 11 桁目。受付区分の文言 → 番号。文言が増えたらここに足す（ここに無い文言の案件は作らない）
RECEIPT_KIND_DIGITS = {"回線新規契約": "0"}
# 12 桁目（3 は STB。このツールでは作らない）
LINE_WORK = "1"
TV_WORK = "2"
# 結果の CSV の「カテゴリー」列に出す名前
WORK_TYPE_NAMES = {LINE_WORK: "回線工事", TV_WORK: "光テレビ"}
# 回線工事は必ず要る。「光テレビ要否」がこの値のときだけ、光テレビも要る
TV_NEEDED = "要"

# ━━ 3. 今あるタスクの見分け方 ━━

# 件名にこの言葉があるタスクだけを見る
SCHEDULE_SUBJECT = "日程調整依頼"
# 連携キーが使えないタスクは、件名のこの言葉でどちらの工事かを見分ける
SUBJECT_WORDS = {LINE_WORK: "回線", TV_WORK: "光テレビ"}
# 連携が正しくできていないタスクに入っている連携キー。これらはお客様ID で突き合わせる
INVALID_KEYS = frozenset({"", "9" * 12, "9" * 10, "01"})
# 件名にこの言葉があるタスクは、電話コンサル
CONSULT_SUBJECT = "電話コンサル"
# 電話コンサルのタスクがこの状況なら、日程調整依頼のタスクは作らない
CONSULT_ACTIVE_STATUSES = frozenset({"対応中", "未着手"})

# ━━ 4. 作るタスクの中身 ━━
# 連携キー・コンタクト・作業会社・所有者は、案件とマスタから決まる

# 件名。{ } の部分は残す（3 の言葉が件名に無いと、次の実行で見つけられず、同じタスクをまた作る）。
# 変える例: f"{SCHEDULE_SUBJECT}（タイプA、{SUBJECT_WORDS[LINE_WORK]}）"
NEW_SUBJECTS = {
    LINE_WORK: f"{SCHEDULE_SUBJECT}（{SUBJECT_WORDS[LINE_WORK]}）",  # 日程調整依頼（回線）
    TV_WORK: f"{SCHEDULE_SUBJECT}（{SUBJECT_WORDS[TV_WORK]}）",  # 日程調整依頼（光テレビ）
}
# 本文。{month} と {day} には「実行した日 + 工事委託会社ごとの日数」の月と日が入る
NEW_BODY = "{month}月{day}日以降にアポを取ってください。"

# ━━ 5. Salesforce の API 名 ━━

TASK_OBJECT = "Task2__c"
TASK_SUBJECT = "Subject__c"
TASK_KEY = "LinkKey__c"  # 連携キー
TASK_CONTACT = "Contact__c"
TASK_BODY = "Body__c"
TASK_WORK_COMPANY = "WorkCompany__c"
TASK_OWNER = "OwnerId"
# タスクの状況（対応中・未着手など）。仮の名前。ほかの API 名と同じく社内で直す
TASK_STATUS = "Status__c"
CONTACT_CUSTOMER_CODE = "CustomerCode__c"
# タスクから紐付いたコンタクトのカスタマーコードをたどる名前（参照項目の __c を __r にする）
TASK_CUSTOMER_CODE = f"{TASK_CONTACT.removesuffix('__c')}__r.{CONTACT_CUSTOMER_CODE}"

# ━━ 6. Access のパススルークエリ（案件）━━
# クエリの名前は config.ini の ACCESS.RECEIPT_QUERY にある（実行のたびに変える値）

COL_RECEIPT_NO = "受付番号"
COL_CUSTOMER_ID = "お客様ID"
COL_CONTRACTOR = "工事委託会社"
COL_WORK_COMPANY = "作業会社"
COL_TEAM = "施工班"
COL_ROUTE = "ルート局"
COL_OLD_NEW = "新旧区分コード"
COL_RECEIPT_KIND = "受付区分"
COL_TV_NEED = "光テレビ要否"

# ━━ 7. Access のマスタ ━━


class Master(NamedTuple):
    """マスタ 1 つ。``key`` 列の値から ``value`` 列の値を引く。"""

    table: str
    key: str
    value: str


LEAD_DAYS_MASTER = Master("m_工事委託会社", key="工事委託会社", value="日数")
ENABLED_MASTER = Master("m_工事委託会社", key="工事委託会社", value="有効")
WORK_COMPANY_MASTER = Master("m_作業会社", key="作業会社", value="SalesforceID")
OWNER_MASTER = Master("m_所有者", key="施工班", value="SalesforceID")
TEAM_MASTER = Master("m_ルート局", key="ルート局", value="施工班")
# 「有効」列がこのどれかなら有効（Access の Yes/No 型は True か -1 で読める）。空欄は無効
ENABLED_VALUES = frozenset({"True", "-1", "1", "有効"})
