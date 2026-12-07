"""
backup_db.py で作ったJSONファイルから memos・users・auth_tokens・lessons を復元する。

安全のため、デフォルトでは既存データは消さずに追記する。
既存データを全部消してから復元したい場合だけ --replace を付ける。

実行方法:
    railway ssh --service <サービス名> -- python scripts/restore_db.py /tmp/full_backup_xxxx.json
    railway ssh --service <サービス名> -- python scripts/restore_db.py /tmp/full_backup_xxxx.json --replace
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg  # noqa: E402

# auth_tokensはusers(id)を参照するFKがあるため、
# 復元(追記)はusers→auth_tokensの順、削除(--replace)はその逆順で行う。
# lessonsは他のテーブルから参照されないので、順序に制約は無い。
TABLES_IN_RESTORE_ORDER = ["memos", "users", "auth_tokens", "lessons"]

# usersのidは、auth_tokens.user_idから参照されている。memos/auth_tokensのidを
# 自動採番し直しても参照するものが無いので問題ないが、usersだけはid自体を
# 保持しないと、既存のauth_tokensの参照先がズレてしまう。
TABLES_PRESERVING_ID = {"users"}


def _insert_rows(conn, table, rows):
    preserve_id = table in TABLES_PRESERVING_ID
    for item in rows:
        columns = list(item) if preserve_id else [k for k in item if k != "id"]
        placeholders = ", ".join(f"%({c})s" for c in columns)
        conn.execute(
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})",
            item,
        )
    if preserve_id and rows:
        # idを明示的に指定したので、次のSERIAL採番が衝突しないよう連番を進めておく
        conn.execute(f"SELECT setval('{table}_id_seq', (SELECT MAX(id) FROM {table}))")


def main():
    if len(sys.argv) < 2:
        print("使い方: python restore_db.py <バックアップJSONのパス> [--replace]")
        sys.exit(1)

    backup_path = Path(sys.argv[1])
    replace = "--replace" in sys.argv[2:]

    data = json.loads(backup_path.read_text(encoding="utf-8"))
    database_url = os.environ["DATABASE_URL"]

    with psycopg.connect(database_url, autocommit=True) as conn:
        if replace:
            # FK制約があるauth_tokensを先に、参照されるusersを後に消す
            for table in reversed(TABLES_IN_RESTORE_ORDER):
                conn.execute(f"TRUNCATE {table} RESTART IDENTITY CASCADE")
            print("既存データを全て削除しました(--replace指定)。")

        counts = {}
        for table in TABLES_IN_RESTORE_ORDER:
            rows = data.get(table, [])
            _insert_rows(conn, table, rows)
            counts[table] = len(rows)

    print(
        f"memos {counts.get('memos', 0)}件・users {counts.get('users', 0)}件・"
        f"auth_tokens {counts.get('auth_tokens', 0)}件・lessons {counts.get('lessons', 0)}件を復元しました。"
    )


if __name__ == "__main__":
    main()
