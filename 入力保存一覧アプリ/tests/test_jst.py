import datetime
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import jst  # noqa: E402

UTC = datetime.timezone.utc


def test_early_morning_in_japan_is_already_the_next_day():
    """第99課題: 本番サーバーはUTCで動いており(実測)、以前は
    datetime.date.today()でメモの日付を付けていたため、日本時間の0時〜8時59分に
    保存したメモが前日の日付になっていた。"""
    # UTC 12月9日 23:30 = 日本時間 12月10日 8:30
    now = datetime.datetime(2026, 12, 9, 23, 30, tzinfo=UTC)
    assert jst.today_jst(now) == datetime.date(2026, 12, 10)


def test_date_changes_at_midnight_japan_time():
    # 日本時間 12月10日 23:59 → まだ10日 / 12月11日 0:00 → 11日
    assert jst.today_jst(datetime.datetime(2026, 12, 10, 14, 59, tzinfo=UTC)) == datetime.date(2026, 12, 10)
    assert jst.today_jst(datetime.datetime(2026, 12, 10, 15, 0, tzinfo=UTC)) == datetime.date(2026, 12, 11)


def test_year_boundary():
    # 日本時間 2027年1月1日 0:00(UTCでは前年12月31日 15:00)
    assert jst.today_jst(datetime.datetime(2026, 12, 31, 15, 0, tzinfo=UTC)) == datetime.date(2027, 1, 1)


def test_defaults_to_current_time():
    # 引数なしでも動き、date型を返す(app.pyからはこの形で呼ぶ)
    assert isinstance(jst.today_jst(), datetime.date)
