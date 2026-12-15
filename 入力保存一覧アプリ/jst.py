import datetime

# 第99課題(引き継ぎ改修): 本番サーバー(Railway)の時計はUTC(実測: TZ未設定・tzname=UTC)。
# datetime.date.today()はサーバーの時計で「今日」を決めるため、日本時間の0時〜8時59分に
# 保存したメモが前日の日付になっていた。利用者は日本にいるので、日付は日本時間で決める。
#
# zoneinfo("Asia/Tokyo")ではなく固定の+9時間にしているのは、日本に夏時間が無く、
# 環境によっては追加パッケージ(tzdata)が要るため(CODING_STANDARDS.md ⑤)。
JST = datetime.timezone(datetime.timedelta(hours=9), "JST")


def today_jst(now=None):
    """日本時間での今日の日付を返す。nowはテスト用(タイムゾーン付きのdatetime)。"""
    if now is None:
        now = datetime.datetime.now(datetime.timezone.utc)
    return now.astimezone(JST).date()
