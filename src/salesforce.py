"""タスク作成（src/create）と本アポ切替（src/switch）で共通の、Salesforce の API 名。"""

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
# 工事準備完了日（日付型）。タスク2 ではなく、紐付いた取引先責任者（Contact）の項目なので、
# 「参照の名前.取引先責任者の項目の API 名」と書く。参照の名前は、タスク2 の参照項目
# Contact__c の __c を __r にしたもの（調べ方は README の「工事準備完了日の API 名」）
TASK_READY_DATE = "Contact__r.ReadyDate__c"
TASK_CREATED = "CreatedDate"  # 作成日時
# 作るタスクだけに入れる項目
TASK_PRIORITY = "Priority__c"  # プライオリティ
TASK_APPOINT_STATUS = "AppointStatus__c"  # アポイントステータス
TASK_WORK_CONTENTS = "WorkContents__c"  # 作業内容
TASK_RECORD_TYPE = "RecordTypeId"  # レコードタイプ
# カスタマーコード（お客様ID）。タスク2 とコンタクトの両方に、同じ名前の項目がある。
# タスクのお客様ID はタスク自身のこの項目で見る（紐付いたコンタクトの値は使わない）
CUSTOMER_CODE = "CustomerCode__c"

# API が使えない間に読む Excel の、タスク2 のテーブル名（「テーブル デザイン」で付ける名前）
TASK_TABLE = "タスク"


def soql_list(values: list[str]) -> str:
    """値を SOQL の IN に並べる形（'A', 'B'）にする（\\ と ' はエスケープする）。"""
    # dict.fromkeys で、順番を保ったまま重複を除く
    escaped = (value.replace("\\", "\\\\").replace("'", "\\'") for value in dict.fromkeys(values))
    return ", ".join(f"'{value}'" for value in escaped)
