"""config.ini に書いた文（件名・本文）に、値を入れる。タスク作成と本アポ切替で共通。"""

from comken.exceptions import ComkenError


def fill(template: object, setting: str, **values: str) -> str:
    """``template`` の ``{名前}`` に ``values`` を入れた文を返す。

    ``setting`` は config.ini のどこの値か（例: [NEW_TASK] BODY）。書き方が違うとき、どこを
    直せばよいかを示すのに使う。
    「/」や「\\」を含む値は、設定の読み込みで場所（Path）になり、文として使えないので止まる。
    """
    if not isinstance(template, str):
        raise ComkenError(
            f"config.ini の {setting} を文として読めません: {template}\n"
            "対処: 「/」や「\\」を使わずに書いてください（設定の読み込みでは場所と見なされます）。"
        )
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError):
        # Python の元のエラー文は英語なので出さない
        names = "・".join(f"{{{name}}}" for name in values)
        raise ComkenError(
            f"config.ini の {setting} の {{ }} が読めません: {template}\n"
            f"対処: {{ }} で書けるのは {names} だけです。"
        ) from None
