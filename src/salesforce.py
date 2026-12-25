"""Salesforce の API 名（オブジェクト・項目）と、SOQL の組み立てに使うもの。

Salesforce 側で名前が変わったら、直すのはこのファイルだけ。タスク作成（src/create）と
本アポ切替（src/switch）のどちらかでしか使わない項目も、ここに置く。
使う側は ``from src.salesforce import Task2`` として ``Task2.SUBJECT`` のように書く。
定数の名前は soql-collector が書き出す ``API名.py`` と同じにしてある（そこから行を写せる）。
"""


class Task2:
    """タスク2（日程調整依頼などのタスク）。"""

    OBJECT = "Task2__c"
    SUBJECT = "Subject__c"
    LINK_KEY = "LinkKey__c"  # 連携キー
    CONTACT = "Contact__c"
    BODY = "Body__c"
    WORK_COMPANY = "WorkCompany__c"
    OWNER_ID = "OwnerId"
    # タスクの状況（対応中・未着手など）。社内で確かめた名前（2026-12-21）
    STATUS = "Status__c"
    CREATED_DATE = "CreatedDate"  # 作成日時
    # カスタマーコード（お客様ID）。タスクのお客様ID はタスク自身のこの項目で見る
    # （紐付いたコンタクトの値は使わない）
    CUSTOMER_CODE = "CustomerCode__c"
    # 工事準備完了日（日付型。本アポ切替が使う）。タスク2 ではなく、紐付いた取引先責任者
    # （Contact）の項目なので、「参照の名前.取引先責任者の項目の API 名」と書く。参照の名前は、
    # 参照項目 Contact__c の __c を __r にしたもの（調べ方は README の「工事準備完了日の API 名」）
    READY_DATE = "Contact__r.ReadyDate__c"
    # アポイントステータス（タスク作成が入れ、本アポ切替が対象をしぼるのに使う）
    APPOINT_STATUS = "AppointStatus__c"
    # ラインステータス（本アポ切替が対象をしぼるのに使う）。仮の名前なので、社内で直す。
    # 取引先責任者の項目なら、READY_DATE と同じく「Contact__r.項目の API 名」と書く
    LINE_STATUS = "LineStatus__c"
    PRIORITY = "Priority__c"  # プライオリティ
    # ── タスク作成が、作るタスクだけに入れる項目 ──
    WORK_CONTENTS = "WorkContents__c"  # 作業内容
    RECORD_TYPE_ID = "RecordTypeId"  # レコードタイプ
    # ── 作らない条件の表（src/create/blocking.py）だけで見る項目は、ここに足す ──
    # 例: MEMO = "Memo__c"  → 表には Task2.MEMO と書く
    # API が使えない間に読む Excel の、テーブル名（「テーブル デザイン」で付ける名前）
    TABLE = "タスク"


class Contact:
    """取引先責任者（コンタクト）。タスク作成が、お客様ID から探す。"""

    OBJECT = "Contact"
    # カスタマーコード（お客様ID）。タスク2 と同じ名前の項目
    CUSTOMER_CODE = "CustomerCode__c"
    # API が使えない間に読む Excel の、テーブル名
    TABLE = "コンタクト"


def soql_list(values: list[str]) -> str:
    """値を SOQL の IN に並べる形（'A', 'B'）にする（\\ と ' はエスケープする）。"""
    # dict.fromkeys で、順番を保ったまま重複を除く
    escaped = (value.replace("\\", "\\\\").replace("'", "\\'") for value in dict.fromkeys(values))
    return ", ".join(f"'{value}'" for value in escaped)
