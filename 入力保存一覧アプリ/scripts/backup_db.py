"""
memos・users・auth_tokensの内容をJSONファイルにバックアップする。

第95課題(SEの型の点検)で、実際に困るのはmemosよりもusers(ログインできなくなる・
課金情報を失う)の方だと分かっていたのに、このスクリプト自体はmemosしか
対象にしていなかった(バックアップ手順.md参照)。その抜けを埋めた。

実行方法(本番/staging問わず、対象のサービスに対して):
    railway ssh --service <サービス名> -- python scripts/backup_db.py

保存先はコンテナ内の一時領域なので、この後 `railway ssh -- cat <パス>` などで
中身を取り出し、手元のパソコンにも保存しておくこと。

⚠️ usersにはpassword_hash(bcryptハッシュ)やstripe_customer_idが含まれるため、
保存先・共有先には注意すること。
"""
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402
from psycopg.rows import dict_row  # noqa: E402


def _serialize(rows):
    data = [dict(row) for row in rows]
    for item in data:
        for key, value in item.items():
            if hasattr(value, "isoformat"):
                item[key] = value.isoformat()
    return data


def main():
    database_url = os.environ["DATABASE_URL"]
    with psycopg.connect(database_url, row_factory=dict_row) as conn:
        memos = _serialize(conn.execute("SELECT * FROM memos ORDER BY id").fetchall())
        users = _serialize(conn.execute("SELECT * FROM users ORDER BY id").fetchall())
        auth_tokens = _serialize(
            conn.execute("SELECT * FROM auth_tokens ORDER BY id").fetchall()
        )
        # 第97課題: 学習ログ機能を追加した際、運用の最低限としてバックアップ対象にも加える
        lessons = _serialize(conn.execute("SELECT * FROM lessons ORDER BY id").fetchall())

    data = {"memos": memos, "users": users, "auth_tokens": auth_tokens, "lessons": lessons}

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out_path = Path(f"/tmp/full_backup_{timestamp}.json")
    out_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    print(
        f"memos {len(memos)}件・users {len(users)}件・auth_tokens {len(auth_tokens)}件・"
        f"lessons {len(lessons)}件を {out_path} に保存しました。"
    )
    print("--- 内容(このJSONをコピーして手元にも保存しておく。password_hash等を含むので取り扱い注意) ---")
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
