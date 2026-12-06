import os
import sys
from pathlib import Path

import psycopg
import pytest
import streamlit as st

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))

import auth  # noqa: E402
import billing  # noqa: E402
import migrate  # noqa: E402


@pytest.fixture(autouse=True)
def clean_db():
    database_url = os.environ["DATABASE_URL"]
    migrate.run_pending_migrations(database_url)
    with psycopg.connect(database_url, autocommit=True) as conn:
        conn.execute("TRUNCATE memos RESTART IDENTITY")
        conn.execute("TRUNCATE auth_tokens, users RESTART IDENTITY CASCADE")
        # 監査ログが残っているとレート制限(直近N分の件数)の判定がテスト間で汚染されるため必ず消す
        conn.execute("TRUNCATE audit_log RESTART IDENTITY")
        # 第61課題: 日次集計テーブルも同じ理由でテスト間に残すと汚染されるため必ず消す
        conn.execute("TRUNCATE daily_action_stats")
        # 第65課題: エージェントが保存するドラフトも同じ理由で必ず消す
        conn.execute("TRUNCATE support_drafts RESTART IDENTITY")
        # 第97課題: 学習ログも同じ理由で必ず消す(漏れていたため、テスト間でデータが
        # 残り続けてtest_lesson_log_delete_removes_entryが失敗する原因になっていた)
        conn.execute("TRUNCATE lessons RESTART IDENTITY")
    yield


@pytest.fixture(autouse=True)
def clear_streamlit_cache():
    """app.py の @st.cache_data(uptime要約など)・@st.cache_resource(マイグレーション確認)が
    前のテストの結果を引きずらないよう、毎テスト開始前にキャッシュを消す。"""
    st.cache_data.clear()
    st.cache_resource.clear()
    yield


@pytest.fixture(autouse=True)
def no_real_email(monkeypatch):
    """テストでは実際にメールを送らず、送信内容だけを記録する。"""
    sent = []

    def fake_send_email(to, subject, body):
        sent.append({"to": to, "subject": subject, "body": body})

    monkeypatch.setattr(auth, "send_email", fake_send_email)
    yield sent
    # 第60課題でメール送信を非同期化したため、テスト終了時にまだキューに
    # 積まれたジョブが残っていると、monkeypatch解除後に本物のResend APIへ
    # 届いてしまう。テストごとに必ず空にしてから次のテストに進む。
    auth.wait_for_pending_emails()


@pytest.fixture(autouse=True)
def no_real_stripe(monkeypatch):
    """テストでは実際にStripeへ接続せず、セッションをメモリ上で模擬する。"""
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_dummy")
    monkeypatch.setenv("STRIPE_PRICE_ID", "price_dummy")
    sessions = {}
    subscriptions_canceled = []

    def fake_request(method, path, data=None):
        if method == "POST" and path == "/checkout/sessions":
            session_id = f"cs_test_{len(sessions) + 1}"
            sessions[session_id] = {
                "id": session_id,
                "url": f"https://stripe.example/checkout/{session_id}",
                "client_reference_id": data.get("client_reference_id"),
                "payment_status": "unpaid",
                "customer": "cus_test_1",
                "subscription": "sub_test_1",
            }
            return sessions[session_id]
        if method == "GET" and path.startswith("/checkout/sessions/"):
            session_id = path.rsplit("/", 1)[-1]
            return sessions.get(session_id, {"payment_status": "unpaid"})
        if method == "DELETE" and path.startswith("/subscriptions/"):
            subscription_id = path.rsplit("/", 1)[-1]
            subscriptions_canceled.append(subscription_id)
            return {"id": subscription_id, "status": "canceled"}
        raise AssertionError(f"unexpected stripe call: {method} {path}")

    monkeypatch.setattr(billing, "_request", fake_request)
    fake_request.sessions = sessions
    fake_request.subscriptions_canceled = subscriptions_canceled
    return sessions
