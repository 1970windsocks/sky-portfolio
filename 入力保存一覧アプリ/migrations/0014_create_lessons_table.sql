-- 第97課題: 実在の課題「クロードコード部の各課題を、PR・成果物リンクと一緒に
-- 検索・一覧できない」を解決するための学習ログ機能。memosと同じく、ownerで
-- 自分のログだけを見られるようにする(第9課題のテナント分離パターンを踏襲)。
CREATE TABLE IF NOT EXISTS lessons (
    id SERIAL PRIMARY KEY,
    owner TEXT NOT NULL,
    lesson_number INTEGER NOT NULL,
    title TEXT NOT NULL,
    completed_date TEXT NOT NULL DEFAULT '',
    pr_url TEXT NOT NULL DEFAULT '',
    artifact_url TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS lessons_owner_idx ON lessons (owner);
