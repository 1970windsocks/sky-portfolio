import os

import psycopg
from psycopg.rows import dict_row


def _connect():
    return psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row)


def list_memos(owner):
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, owner, text, category, date, is_favorite, comment FROM memos WHERE owner = %s ORDER BY id",
            (owner,),
        ).fetchall()
    return [dict(row) for row in rows]


def set_comment(memo_id, owner, comment):
    # ownerも一致条件に含めることで、他人のメモIDを指定されても操作できないようにする(テナント越境ゼロ)
    with _connect() as conn:
        conn.execute(
            "UPDATE memos SET comment = %s WHERE id = %s AND owner = %s",
            (comment, memo_id, owner),
        )


def set_favorite(memo_id, owner, is_favorite):
    # ownerも一致条件に含めることで、他人のメモIDを指定されても操作できないようにする(テナント越境ゼロ)
    with _connect() as conn:
        conn.execute(
            "UPDATE memos SET is_favorite = %s WHERE id = %s AND owner = %s",
            (is_favorite, memo_id, owner),
        )


def insert_memo(owner, text, category="", date=""):
    with _connect() as conn:
        conn.execute(
            "INSERT INTO memos (owner, text, category, date) VALUES (%s, %s, %s, %s)",
            (owner, text, category, date),
        )


def update_memo(memo_id, owner, text, category=None):
    # ownerも一致条件に含めることで、他人のメモIDを指定されても操作できないようにする(テナント越境ゼロ)
    with _connect() as conn:
        if category is None:
            conn.execute(
                "UPDATE memos SET text = %s WHERE id = %s AND owner = %s", (text, memo_id, owner)
            )
        else:
            conn.execute(
                "UPDATE memos SET text = %s, category = %s WHERE id = %s AND owner = %s",
                (text, category, memo_id, owner),
            )


def delete_memo(memo_id, owner):
    # ownerも一致条件に含めることで、他人のメモIDを指定されても削除できないようにする(テナント越境ゼロ)
    with _connect() as conn:
        conn.execute("DELETE FROM memos WHERE id = %s AND owner = %s", (memo_id, owner))


# 第97課題: 学習ログ(クロードコード部の各課題をPR・成果物リンクと一緒に記録する機能)


def list_lessons(owner):
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, lesson_number, title, completed_date, pr_url, artifact_url, note "
            "FROM lessons WHERE owner = %s ORDER BY lesson_number",
            (owner,),
        ).fetchall()
    return [dict(row) for row in rows]


def insert_lesson(owner, lesson_number, title, completed_date="", pr_url="", artifact_url="", note=""):
    with _connect() as conn:
        conn.execute(
            "INSERT INTO lessons (owner, lesson_number, title, completed_date, pr_url, artifact_url, note) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (owner, lesson_number, title, completed_date, pr_url, artifact_url, note),
        )


def delete_lesson(lesson_id, owner):
    # ownerも一致条件に含めることで、他人のログIDを指定されても削除できないようにする(テナント越境ゼロ)
    with _connect() as conn:
        conn.execute("DELETE FROM lessons WHERE id = %s AND owner = %s", (lesson_id, owner))
