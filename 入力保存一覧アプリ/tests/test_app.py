import datetime
import os
import sys
from pathlib import Path

import psycopg
from streamlit.testing.v1 import AppTest

APP_DIR = Path(__file__).resolve().parent.parent
APP_PATH = str(APP_DIR / "app.py")

sys.path.insert(0, str(APP_DIR))
import ai_category  # noqa: E402
import audit  # noqa: E402
import auth  # noqa: E402
import billing  # noqa: E402
import db  # noqa: E402
import jst  # noqa: E402


def set_plan(username, plan):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute("UPDATE users SET plan = %s WHERE username = %s", (plan, username))


def create_verified_user(username, email, password, role="user"):
    success, message = auth.create_user(username, email, password)
    assert success, message
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute(
            "UPDATE users SET is_verified = true, role = %s WHERE username = %s",
            (role, username),
        )


def make_app():
    return AppTest.from_file(APP_PATH, default_timeout=15)


def login(at, username, password):
    at.run()
    at.text_input(key="login_username").input(username)
    at.text_input(key="login_password").input(password)
    [b for b in at.button if b.label == "ログイン"][0].click().run()


def extract_link(sent_emails, marker):
    body = sent_emails[-1]["body"]
    for line in body.splitlines():
        if marker in line:
            return line.strip()
    return body.strip().splitlines()[-1]


def test_signup_then_login_blocked_until_verified(no_real_email):
    at = make_app()
    at.run()

    at.text_input(key="signup_username").input("newuser")
    at.text_input(key="signup_email").input("newuser@example.com")
    at.text_input(key="signup_password").input("password123")
    [b for b in at.button if b.label == "登録する"][0].click().run()
    auth.wait_for_pending_emails()

    assert any("確認メール" in s.value for s in at.success)
    assert len(no_real_email) == 1
    assert no_real_email[0]["to"] == "newuser@example.com"

    # 確認前はログインできない
    login(at, "newuser", "password123")
    assert any("確認がまだ完了していません" in e.value for e in at.error)


def test_verify_link_then_login_succeeds(no_real_email):
    at = make_app()
    at.run()
    at.text_input(key="signup_username").input("newuser")
    at.text_input(key="signup_email").input("newuser@example.com")
    at.text_input(key="signup_password").input("password123")
    [b for b in at.button if b.label == "登録する"][0].click().run()
    auth.wait_for_pending_emails()

    link = extract_link(no_real_email, "?verify=")
    token = link.split("?verify=")[1]

    at2 = make_app()
    at2.query_params["verify"] = token
    at2.run()
    assert any("確認が完了しました" in s.value for s in at2.success)

    login(at2, "newuser", "password123")
    assert at2.session_state["username"] == "newuser"


def test_wrong_password_shows_error():
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "wrongpass")

    assert any("違います" in e.value for e in at.error)
    assert at.session_state["username"] is None


def test_password_reset_flow(no_real_email):
    create_verified_user("tester", "tester@example.com", "oldpass123")

    at = make_app()
    at.run()
    with_expander = at.text_input(key="forgot_email")
    with_expander.input("tester@example.com")
    [b for b in at.button if b.label == "再設定メールを送る"][0].click().run()
    auth.wait_for_pending_emails()

    link = extract_link(no_real_email, "?reset=")
    token = link.split("?reset=")[1]

    at2 = make_app()
    at2.query_params["reset"] = token
    at2.run()
    at2.text_input(key="reset_password").input("newpass456")
    at2.text_input(key="reset_password_confirm").input("newpass456")
    [b for b in at2.button if b.label == "パスワードを再設定する"][0].click().run()

    login(at2, "tester", "oldpass123")
    assert any("違います" in e.value for e in at2.error)

    at3 = make_app()
    login(at3, "tester", "newpass456")
    assert at3.session_state["username"] == "tester"


def test_login_then_save_item_appears_in_list():
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")
    assert at.session_state["username"] == "tester"

    at.text_input[0].input("牛乳を買う")
    [b for b in at.button if b.label == "保存"][0].click().run()
    assert any("牛乳を買う" in s.value for s in at.success)

    at.run()  # 保存後、次の再描画で一覧に反映される
    assert any("牛乳を買う" in m.value for m in at.markdown)
    assert any("現在 1 件保存されています" in c.value for c in at.caption)


def test_empty_text_shows_warning():
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")

    at.text_input[0].input("   ")
    [b for b in at.button if b.label == "保存"][0].click().run()

    assert any("何か入力してください" in w.value for w in at.warning)


def test_cross_tenant_isolation():
    """顧客Aで保存したデータが、顧客Bには絶対に見えないことを確認する。"""
    create_verified_user("tenant_a", "a@example.com", "passA1234")
    create_verified_user("tenant_b", "b@example.com", "passB1234")

    at = make_app()
    login(at, "tenant_a", "passA1234")
    at.text_input[0].input("Aだけの秘密メモ")
    [b for b in at.button if b.label == "保存"][0].click().run()
    at.run()
    assert any("Aだけの秘密メモ" in m.value for m in at.markdown)

    [b for b in at.button if b.label == "ログアウト"][0].click().run()
    assert at.session_state["username"] is None

    login(at, "tenant_b", "passB1234")
    assert at.session_state["username"] == "tenant_b"

    visible_text = " ".join(m.value for m in at.markdown)
    assert "Aだけの秘密メモ" not in visible_text
    assert any("現在 0 件保存されています" in c.value for c in at.caption)


def test_toggle_favorite():
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")

    at.text_input[0].input("牛乳を買う")
    [b for b in at.button if b.label == "保存"][0].click().run()
    at.run()

    # 第92課題: 読み上げソフトでも意味が伝わるよう、ボタンの文字に
    # 「お気に入り」を含めた(以前は記号「☆」「⭐」のみだった)。
    fav_button = [b for b in at.button if b.key and b.key.startswith("fav_")][0]
    assert fav_button.label == "☆ お気に入り"

    fav_button.click().run()
    fav_button = [b for b in at.button if b.key and b.key.startswith("fav_")][0]
    assert fav_button.label == "⭐ お気に入り"


def test_favorite_count_is_shown_in_caption():
    """第74課題: ①箱を用意→②一件ずつ確認→③お気に入りなら箱を増やす→④表示する、
    という自分で考えた手順通りに実装されているかを確認する。"""
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")

    at.text_input[0].input("牛乳を買う")
    [b for b in at.button if b.label == "保存"][0].click().run()
    at.run()
    at.text_input[0].input("卵を買う")
    [b for b in at.button if b.label == "保存"][0].click().run()
    at.run()

    assert any("お気に入り 0 件" in c.value for c in at.caption)

    fav_button = [b for b in at.button if b.key and b.key.startswith("fav_")][0]
    fav_button.click().run()

    assert any("お気に入り 1 件" in c.value for c in at.caption)


def test_memo_comment_can_be_saved_and_has_a_length_limit():
    """第75課題: AIが書いたコメント欄に長さ制限が無い抜けを、見比べて見つけ、
    MAX_COMMENT_LENGTHを追加して直した。実際に保存できることと、
    入力欄に文字数上限が設定されていることの両方を確認する。"""
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")

    at.text_input[0].input("牛乳を買う")
    [b for b in at.button if b.label == "保存"][0].click().run()
    at.run()

    comment_input = [
        w for w in at.text_input if w.key and w.key.startswith("comment_")
    ][0]
    assert comment_input.max_chars == 200

    comment_input.input("明日忘れずに")
    [b for b in at.button if b.key and b.key.startswith("save_comment_")][0].click().run()
    at.run()

    assert any("明日忘れずに" in w.value for w in at.text_input if w.key and w.key.startswith("comment_"))


def test_free_plan_blocks_at_limit():
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")

    for i in range(billing.FREE_MEMO_LIMIT):
        at.text_input[0].input(f"メモ{i}")
        [b for b in at.button if b.label == "保存"][0].click().run()
        at.run()

    assert any(f"現在 {billing.FREE_MEMO_LIMIT} 件保存されています" in c.value for c in at.caption)

    at.text_input[0].input("上限を超える1件")
    [b for b in at.button if b.label == "保存"][0].click().run()

    assert any("Freeプランは" in w.value and "までです" in w.value for w in at.warning)
    # アップグレード用のリンクが作られている(Stripeへの実接続はモック済み)
    assert "checkout_url" in at.session_state
    assert at.session_state["checkout_url"].startswith("https://stripe.example/")


def test_checkout_success_upgrades_plan(no_real_stripe):
    create_verified_user("tester", "tester@example.com", "pass1234")

    at = make_app()
    login(at, "tester", "pass1234")
    for i in range(billing.FREE_MEMO_LIMIT):
        at.text_input[0].input(f"メモ{i}")
        [b for b in at.button if b.label == "保存"][0].click().run()
        at.run()
    # 「アップグレード」導線を出させ、Checkout Sessionを作らせる
    at.text_input[0].input("もう1件")
    [b for b in at.button if b.label == "保存"][0].click().run()
    session_id = at.session_state["checkout_url"].rsplit("/", 1)[-1]

    # Stripe上で支払いが完了した状態を模擬する
    no_real_stripe[session_id]["payment_status"] = "paid"

    at2 = make_app()
    at2.query_params["checkout_success"] = "1"
    at2.query_params["session_id"] = session_id
    at2.run()
    assert any("アップグレードが完了しました" in s.value for s in at2.success)

    assert billing.get_plan("tester") == "pro"


def test_pro_plan_has_no_limit():
    create_verified_user("tester", "tester@example.com", "pass1234")
    set_plan("tester", "pro")

    at = make_app()
    login(at, "tester", "pass1234")

    for i in range(billing.FREE_MEMO_LIMIT + 2):
        at.text_input[0].input(f"メモ{i}")
        [b for b in at.button if b.label == "保存"][0].click().run()
        at.run()

    assert any(
        f"現在 {billing.FREE_MEMO_LIMIT + 2} 件保存されています" in c.value for c in at.caption
    )
    assert not any("Freeプランは" in w.value for w in at.warning)


def test_downgraded_user_is_blocked_after_subscription_canceled_webhook():
    """第50課題: このアプリで一番大事な機能=課金の払い戻し保護をテストする。

    Proの間に月5件を超えて保存したユーザーが、Stripeから解約イベント
    (customer.subscription.deleted)を受けてFreeへ落とされたら、以後は
    実際の画面操作でも新規保存がブロックされることを確認する。
    ここが壊れると「解約されたのに無制限に使い続けられる」という
    お金に直結する不具合になるため、最優先でテストすべき機能。
    """
    create_verified_user("tester", "tester@example.com", "pass1234")
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        conn.execute(
            "UPDATE users SET plan = 'pro', stripe_customer_id = %s WHERE username = %s",
            ("cus_downgrade_test", "tester"),
        )

    at = make_app()
    login(at, "tester", "pass1234")
    for i in range(billing.FREE_MEMO_LIMIT + 3):
        at.text_input[0].input(f"メモ{i}")
        [b for b in at.button if b.label == "保存"][0].click().run()
        at.run()
    assert not any("Freeプランは" in w.value for w in at.warning)  # Pro中はまだブロックされない

    # Stripeから解約イベントが届いた状態を模擬する(webhook_server.pyが実際に呼ぶのと同じ関数)
    billing.apply_subscription_event(
        {
            "type": "customer.subscription.deleted",
            "data": {"object": {"customer": "cus_downgrade_test"}},
        }
    )

    at2 = make_app()
    login(at2, "tester", "pass1234")
    at2.text_input[0].input("解約後の1件")
    [b for b in at2.button if b.label == "保存"][0].click().run()

    assert any("Freeプランは" in w.value and "までです" in w.value for w in at2.warning)


def test_admin_dashboard_visible_only_to_admin():
    create_verified_user("bosssan", "boss@example.com", "pass1234", role="admin")
    create_verified_user("staffsan", "staff@example.com", "pass1234", role="user")

    at_admin = make_app()
    login(at_admin, "bosssan", "pass1234")
    assert any("管理者ダッシュボード" in e.label for e in at_admin.expander)

    at_user = make_app()
    login(at_user, "staffsan", "pass1234")
    assert not any("管理者ダッシュボード" in e.label for e in at_user.expander)


def test_free_plan_csv_export_is_locked():
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")

    assert any("CSVエクスポートはProプラン限定" in c.value for c in at.caption)


def test_pro_plan_csv_export_is_not_locked():
    create_verified_user("tester", "tester@example.com", "pass1234")
    set_plan("tester", "pro")
    at = make_app()
    login(at, "tester", "pass1234")

    assert not any("CSVエクスポートはProプラン限定" in c.value for c in at.caption)


def test_monthly_plan_caption_shows_month_wording():
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")

    assert any("Free(月" in c.value and "今月" in c.value for c in at.caption)


def test_save_with_category_shows_metadata():
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")

    at.text_input[0].input("会議メモ")
    at.text_input[1].input("仕事")
    [b for b in at.button if b.label == "保存"][0].click().run()
    at.run()  # 保存後、次の再描画で一覧に反映される

    assert any("会議メモ" in m.value for m in at.markdown)
    # 第92課題: コントラスト不足(実測3.68:1)のst.captionから、
    # 地の文と同じ濃さのst.writeに変えたため、ここもat.markdownで検証する。
    assert any("🏷️ 仕事" in m.value for m in at.markdown)
    assert any("📅 " in m.value for m in at.markdown)


def test_saved_memo_date_uses_japan_time(monkeypatch):
    """第99課題: 保存時の日付はサーバーの時計(UTC)ではなく、日本時間の今日になる。"""
    monkeypatch.setattr(jst, "today_jst", lambda: datetime.date(2026, 12, 10))
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")

    at.text_input[0].input("朝のメモ")
    [b for b in at.button if b.label == "保存"][0].click().run()

    assert [m["date"] for m in db.list_memos("tester")] == ["2026-12-10"]


def test_search_filters_list():
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")

    at.text_input[0].input("牛乳を買う")
    [b for b in at.button if b.label == "保存"][0].click().run()
    at.text_input[0].input("本を読む")
    [b for b in at.button if b.label == "保存"][0].click().run()

    at.text_input(key="search_query").input("牛乳").run()

    visible_text = " ".join(m.value for m in at.markdown)
    assert "牛乳を買う" in visible_text
    assert "本を読む" not in visible_text


def test_category_filter_narrows_list():
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")

    at.text_input[0].input("会議メモ")
    at.text_input[1].input("仕事")
    [b for b in at.button if b.label == "保存"][0].click().run()
    at.run()  # 保存後、次の再描画で一覧に反映される
    at.text_input[0].input("旅行のアイデア")
    at.text_input[1].input("プライベート")
    [b for b in at.button if b.label == "保存"][0].click().run()
    at.run()  # 保存後、次の再描画で一覧に反映される

    at.selectbox(key="category_filter").select("仕事").run()

    visible_text = " ".join(m.value for m in at.markdown)
    assert "会議メモ" in visible_text
    assert "旅行のアイデア" not in visible_text


def test_sort_order_changes_display_order():
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")

    at.text_input[0].input("最初のメモ")
    [b for b in at.button if b.label == "保存"][0].click().run()
    at.run()  # 保存後、次の再描画で一覧に反映される
    at.text_input[0].input("次のメモ")
    [b for b in at.button if b.label == "保存"][0].click().run()
    at.run()  # 保存後、次の再描画で一覧に反映される

    # デフォルトは「新しい順」: 後から保存したものが先に表示される
    texts_newest_first = [m.value for m in at.markdown]
    assert texts_newest_first.index("次のメモ") < texts_newest_first.index("最初のメモ")

    at.radio(key="sort_order").set_value("古い順").run()
    texts_oldest_first = [m.value for m in at.markdown]
    assert texts_oldest_first.index("最初のメモ") < texts_oldest_first.index("次のメモ")


def test_text_length_limit_shows_error():
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")

    at.text_input[0].input("あ" * 2001)  # app.py の MAX_TEXT_LENGTH(2000)を超える長さ
    [b for b in at.button if b.label == "保存"][0].click().run()

    assert any("内容が長すぎます" in e.value for e in at.error)


def test_category_length_limit_shows_error():
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")

    at.text_input[0].input("普通のメモ")
    at.text_input[1].input("あ" * 51)
    [b for b in at.button if b.label == "保存"][0].click().run()

    assert any("カテゴリーが長すぎます" in e.value for e in at.error)


def test_cross_tenant_cannot_mutate_via_direct_id():
    """他人のメモIDを直接指定しても更新・削除・お気に入り切替ができないことを確認する(テナント越境ゼロの再確認)。"""
    create_verified_user("tenant_a", "a2@example.com", "passA1234")
    create_verified_user("tenant_b", "b2@example.com", "passB1234")

    db.insert_memo("tenant_a", "Aだけの秘密メモ")
    memo_id = db.list_memos("tenant_a")[0]["id"]

    # Bが直接IDを指定しても、DB層のowner検証で無視される
    db.update_memo(memo_id, "tenant_b", "書き換えました")
    db.delete_memo(memo_id, "tenant_b")
    db.set_favorite(memo_id, "tenant_b", True)

    remaining = db.list_memos("tenant_a")
    assert len(remaining) == 1
    assert remaining[0]["text"] == "Aだけの秘密メモ"
    assert remaining[0]["is_favorite"] is False


def test_login_locks_out_after_repeated_failures():
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()

    for _ in range(5):
        login(at, "tester", "wrongpass")
        assert any("違います" in e.value for e in at.error)

    # 直近の失敗が多すぎるため、正しいパスワードでもロックアウトされる
    login(at, "tester", "pass1234")
    assert any("試行回数が多すぎます" in e.value for e in at.error)
    assert at.session_state["username"] is None


def test_signup_and_login_are_logged(no_real_email):
    at = make_app()
    at.run()
    at.text_input(key="signup_username").input("newuser")
    at.text_input(key="signup_email").input("newuser@example.com")
    at.text_input(key="signup_password").input("password123")
    [b for b in at.button if b.label == "登録する"][0].click().run()
    auth.wait_for_pending_emails()

    entries = audit.recent_entries()
    assert any(e["action"] == "signup" and e["username"] == "newuser" for e in entries)

    link = extract_link(no_real_email, "?verify=")
    token = link.split("?verify=")[1]
    at2 = make_app()
    at2.query_params["verify"] = token
    at2.run()

    login(at2, "newuser", "password123")
    assert at2.session_state["username"] == "newuser"

    entries = audit.recent_entries()
    assert any(e["action"] == "login_success" and e["username"] == "newuser" for e in entries)


def test_password_reset_rate_limited_after_repeated_requests(no_real_email):
    create_verified_user("tester", "tester@example.com", "oldpass123")
    auth.wait_for_pending_emails()
    # create_verified_user自体が確認メールを1通送っているので、ここが起点の件数になる
    sent_before_reset_requests = len(no_real_email)

    at = make_app()
    at.run()

    for _ in range(3):
        at.text_input(key="forgot_email").input("tester@example.com")
        [b for b in at.button if b.label == "再設定メールを送る"][0].click().run()
    auth.wait_for_pending_emails()

    assert len(no_real_email) == sent_before_reset_requests + 3  # 3回までは送られる

    at.text_input(key="forgot_email").input("tester@example.com")
    [b for b in at.button if b.label == "再設定メールを送る"][0].click().run()
    auth.wait_for_pending_emails()

    # 4回目は送信枠を超えたため、実際には送られない(文言は変わらない)
    assert len(no_real_email) == sent_before_reset_requests + 3


def test_onboarding_message_shown_until_first_save():
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")

    assert any("はじめての方へ" in i.value for i in at.info)

    at.text_input[0].input("最初のメモ")
    [b for b in at.button if b.label == "保存"][0].click().run()
    at.run()  # 保存後、次の再描画で一覧に反映される

    assert not any("はじめての方へ" in i.value for i in at.info)


def test_admin_dashboard_shows_customer_list(monkeypatch):
    import ops

    monkeypatch.setattr(ops, "uptime_summary", lambda: None)

    create_verified_user("bosssan", "boss@example.com", "pass1234", role="admin")
    create_verified_user("staffsan", "staff@example.com", "pass1234", role="user")

    at = make_app()
    login(at, "bosssan", "pass1234")

    table_text = " ".join(str(df.value) for df in at.dataframe)
    assert "bosssan" in table_text
    assert "staffsan" in table_text


def test_uptime_fetch_failure_is_logged_not_silently_swallowed(monkeypatch):
    """第53課題(ポストモーテム): 稼働状況の取得が失敗しても、以前は何も記録が
    残らず気づけなかった。監査ログに残り、画面にも失敗が分かる表示が出ることを確認する。"""
    import ops

    def broken_uptime_summary():
        raise RuntimeError("GitHub APIがレート制限に達しました")

    monkeypatch.setattr(ops, "uptime_summary", broken_uptime_summary)
    create_verified_user("bosssan", "boss@example.com", "pass1234", role="admin")

    at = make_app()
    login(at, "bosssan", "pass1234")

    assert any("取得に失敗しました" in c.value for c in at.caption)
    entries = audit.recent_entries(20)
    assert any(e["action"] == "uptime_summary_failed" for e in entries)


def test_terms_page_is_public():
    at = make_app()
    at.query_params["terms"] = "1"
    at.run()
    assert any("利用規約" in h.value for h in at.subheader)


def test_tokushoho_page_is_public():
    at = make_app()
    at.query_params["tokushoho"] = "1"
    at.run()
    assert any("特定商取引法に基づく表記" in h.value for h in at.subheader)


def test_privacy_page_is_public():
    at = make_app()
    at.query_params["privacy"] = "1"
    at.run()
    assert any("プライバシーポリシー" in h.value for h in at.subheader)


def test_login_screen_has_legal_links():
    at = make_app()
    at.run()
    assert any("利用規約" in c.value for c in at.caption)


def test_admin_dashboard_caches_uptime_summary_across_reruns(monkeypatch):
    """第48課題: 画面のどこかを操作するたびにStreamlit全体が再実行されても、
    GitHubへの実際の問い合わせ(ops.uptime_summary)は使い回されて増えないことを確認する。"""
    import ops

    call_count = {"n": 0}

    def fake_uptime_summary():
        call_count["n"] += 1
        return {
            "total": 10,
            "success": 10,
            "percentage": 100.0,
            "slo_target": 99.5,
            "meets_slo": True,
        }

    monkeypatch.setattr(ops, "uptime_summary", fake_uptime_summary)
    create_verified_user("bosssan", "boss@example.com", "pass1234", role="admin")

    at = make_app()
    login(at, "bosssan", "pass1234")
    assert call_count["n"] == 1

    # 管理画面と直接関係ない操作でも、Streamlitはスクリプト全体を再実行する
    at.text_input(key="customer_query").input("bo").run()

    assert call_count["n"] == 1, "キャッシュが効いていれば2回目はGitHubへ問い合わせないはず"


def test_migrations_are_checked_only_once_across_reruns(monkeypatch):
    """第49課題: マイグレーション確認が @st.cache_resource で1回だけになり、
    以後の再実行では呼ばれないことを確認する。"""
    import migrate

    call_count = {"n": 0}
    original = migrate.run_pending_migrations

    def counting_run_pending_migrations(database_url):
        call_count["n"] += 1
        return original(database_url)

    monkeypatch.setattr(migrate, "run_pending_migrations", counting_run_pending_migrations)

    create_verified_user("tester", "tester@example.com", "pass1234")

    at = make_app()
    login(at, "tester", "pass1234")
    assert call_count["n"] == 1

    at.text_input[0].input("何か入力").run()

    assert call_count["n"] == 1, "キャッシュが効いていれば2回目はマイグレーション確認をしないはず"


def test_ai_category_suggestion_is_rate_limited(monkeypatch):
    """第72課題: 第67課題の脅威モデルで⚠️未対策だった「ボタン連打によるコスト爆発」を
    実際に防げているか確認する。直近の呼び出し回数が上限に達していれば、
    AIを一切呼ばずに警告だけ出すことを検証する。"""
    create_verified_user("tester", "tester@example.com", "pass1234")

    # UIで10件のメモを用意するより単純に、制限に達している状態を直接作る
    for _ in range(10):
        audit.log_action("tester", "ai_category_suggest")

    def fail_if_called(api_key, text, existing_categories):
        raise AssertionError("レート制限に達しているのにAPIを呼んではいけない")

    monkeypatch.setattr(ai_category, "suggest_category", fail_if_called)

    at = make_app()
    login(at, "tester", "pass1234")
    at.text_input[0].input("テストメモ")
    [b for b in at.button if b.label == "保存"][0].click().run()
    at.run()  # 保存後、次の再描画で一覧に反映される

    suggest_button = [b for b in at.button if b.key and b.key.startswith("ai_category_")][0]
    suggest_button.click().run()

    assert any("呼び出しすぎ" in w.value for w in at.warning)


def test_rag_question_is_rate_limited(monkeypatch):
    """第72課題: 管理者用のRAG質問も同じレート制限で守られていることを確認する。"""
    import rag

    create_verified_user("bosssan", "boss@example.com", "pass1234", role="admin")

    for _ in range(10):
        audit.log_action("bosssan", "ai_rag_question")

    def fail_if_called(api_key, index, question, top_k=3):
        raise AssertionError("レート制限に達しているのにAPIを呼んではいけない")

    monkeypatch.setattr(rag, "answer_question", fail_if_called)

    at = make_app()
    login(at, "bosssan", "pass1234")
    at.text_input(key="rag_question").input("支払いが遅れたらどうなりますか")
    [b for b in at.button if b.key == "ask_rag"][0].click().run()

    assert any("呼び出しすぎ" in w.value for w in at.warning)


def test_support_agent_run_is_rate_limited(monkeypatch):
    """第76課題のリファクタリング(_ai_rate_limit_ok()への集約)で、
    3箇所目(エージェント実行)の動きが変わっていないことを確認する。
    以前は個別にテストされていなかったので、ここで追加する。"""
    import support_agent

    create_verified_user("bosssan", "boss@example.com", "pass1234", role="admin")

    for _ in range(10):
        audit.log_action("bosssan", "ai_agent_run")

    def fail_if_called(api_key, index, question, max_search_attempts=2):
        raise AssertionError("レート制限に達しているのにAPIを呼んではいけない")

    monkeypatch.setattr(support_agent, "run_agent", fail_if_called)

    at = make_app()
    login(at, "bosssan", "pass1234")
    at.text_input(key="agent_question").input("返品はできますか")
    [b for b in at.button if b.key == "run_support_agent"][0].click().run()

    assert any("呼び出しすぎ" in w.value for w in at.warning)


def test_lesson_log_can_be_added_and_listed():
    """第97課題: 学習ログの要件①②(登録できる・一覧に出る)を満たしているか確認する。"""
    create_verified_user("tester", "tester@example.com", "pass1234")
    at = make_app()
    login(at, "tester", "pass1234")

    at.number_input(key="lesson_number_input").set_value(97)
    at.text_input(key="lesson_date_input").input("2026-12-06")
    at.text_input(key="lesson_title_input").input("一人で最後まで通す")
    at.text_input(key="lesson_pr_url_input").input("https://github.com/example/pr/1")
    at.text_input(key="lesson_artifact_url_input").input("https://claude.ai/artifact/example")
    [b for b in at.button if b.label == "記録する"][0].click().run()

    assert any("第97課題" in m.value and "一人で最後まで通す" in m.value for m in at.markdown)


def test_lesson_log_search_filters_by_number_and_title():
    """第97課題: 学習ログの要件③(課題番号・タイトルで検索できる)を満たしているか確認する。"""
    create_verified_user("tester", "tester@example.com", "pass1234")
    db.insert_lesson("tester", 90, "UX改善", "2026-11-20")
    db.insert_lesson("tester", 97, "一気通貫", "2026-12-06")

    at = make_app()
    login(at, "tester", "pass1234")

    at.text_input(key="lesson_query").input("97").run()
    assert any("第97課題" in m.value for m in at.markdown)
    assert not any("第90課題" in m.value for m in at.markdown)


def test_lesson_log_delete_removes_entry():
    """第97課題: 自分のログだけを削除でき、テナント越境が無いことを確認する。"""
    create_verified_user("tester", "tester@example.com", "pass1234")
    db.insert_lesson("tester", 97, "一気通貫", "2026-12-06")

    at = make_app()
    login(at, "tester", "pass1234")

    assert any("第97課題" in m.value for m in at.markdown)
    [b for b in at.button if b.key and b.key.startswith("del_lesson_")][0].click().run()

    assert not any("第97課題" in m.value for m in at.markdown)


def test_ask_my_memos_only_sends_own_memos(monkeypatch):
    """第98課題: 「メモに聞く」がAIに渡すのは、ログイン中の本人のメモだけ(テナント越境ゼロ)。"""
    import memo_rag

    create_verified_user("alice", "alice@example.com", "pass1234")
    db.insert_memo("alice", "歯医者の予約 11月14日", "予定", "2026-11-01")
    db.insert_memo("bob", "ボブの秘密の暗証番号 1234", "秘密", "2026-11-01")

    seen = {}

    def fake_ask(api_key, memos, question):
        seen["texts"] = [m["text"] for m in memos]
        return {"found": False, "answer": memo_rag.NOT_FOUND_MESSAGE, "citations": [],
                "dropped_ids": [], "candidate_count": len(memos)}

    monkeypatch.setattr(memo_rag, "ask_my_memos", fake_ask)

    at = make_app()
    login(at, "alice", "pass1234")
    at.text_input(key="memo_question").input("暗証番号は?")
    [b for b in at.button if b.key == "ask_my_memos"][0].click().run()

    assert seen["texts"] == ["歯医者の予約 11月14日"]


def test_ask_my_memos_is_rate_limited(monkeypatch):
    import memo_rag

    create_verified_user("alice", "alice@example.com", "pass1234")
    db.insert_memo("alice", "歯医者の予約 11月14日", "予定", "2026-11-01")
    for _ in range(10):
        audit.log_action("alice", "ai_memo_question")

    def fail_if_called(api_key, memos, question):
        raise AssertionError("レート制限に達しているのにAPIを呼んではいけない")

    monkeypatch.setattr(memo_rag, "ask_my_memos", fail_if_called)

    at = make_app()
    login(at, "alice", "pass1234")
    at.text_input(key="memo_question").input("歯医者いつ?")
    [b for b in at.button if b.key == "ask_my_memos"][0].click().run()

    assert any("呼び出しすぎ" in w.value for w in at.warning)
