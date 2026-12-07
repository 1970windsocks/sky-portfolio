import csv
import datetime
import io
import os

import streamlit as st

import ai_category
import auth
import audit
import billing
import db
import legal
import memo_rag
import migrate
import ops
import rag
import support_agent

MAX_TEXT_LENGTH = 2000
MAX_CATEGORY_LENGTH = 50
MAX_AI_QUESTION_LENGTH = 500  # 第69課題のレビューで見つけた抜け: メモ本文(MAX_TEXT_LENGTH)
# には長さ制限があるのに、RAG・エージェントへの質問欄には無かった。長すぎる入力を
# そのままClaude APIに渡すと、コストやトークン上限エラーにつながるため制限する。
MAX_COMMENT_LENGTH = 200  # 第75課題: AIが書いたコメント欄に長さ制限が無いという抜けを、
# 金子さんが自分の目で見つけて指摘した。CODING_STANDARDS.mdの約束事(⑥ユーザー入力には
# 必ず長さ制限を付ける)に沿って追加する。

MEMO_PAGE_SIZE = 20  # 第96課題(アーキテクト編の復習・スケール): 一覧を全件一度に描画すると、
# メモ件数が増えるほどStreamlitのウィジェット生成コスト(1件につき入力欄+ボタン数個)が
# 線形に増えて重くなる。最初はこの件数だけ描画し、「もっと見る」で段階的に増やす。

AI_FEATURE_RATE_LIMIT = 10  # 第72課題: 第67課題の脅威モデルで「ボタン連打による
AI_FEATURE_RATE_WINDOW_MINUTES = 1  # コスト爆発」を⚠️未対策として洗い出していたのを、
# ここで実際に埋める。/api/memos(第48課題)と同じ、audit.recent_count()を使った
# レート制限のパターンに合わせている。

st.set_page_config(page_title="入力保存アプリ", page_icon="📝", layout="centered")


@st.cache_resource
def _run_migrations_once():
    """マイグレーション確認はアプリ起動時に1回で十分。
    以前はモジュール直下に書いていたため、Streamlitが再実行するたびに
    (=画面上の何を操作しても)毎回DBへ接続してチェックし直していた。"""
    migrate.run_pending_migrations(os.environ["DATABASE_URL"])
    return True


_run_migrations_once()

if "editing_id" not in st.session_state:
    st.session_state.editing_id = None

if "username" not in st.session_state:
    st.session_state.username = None

if "role" not in st.session_state:
    st.session_state.role = None

if "visible_limit" not in st.session_state:
    st.session_state.visible_limit = MEMO_PAGE_SIZE


@st.cache_data(ttl=60)
def _cached_uptime_summary():
    """ops.uptime_summary()のキャッシュ付きラッパー。60秒だけ結果を使い回す。"""
    return ops.uptime_summary()


@st.cache_resource
def _legal_rag_index():
    """利用規約・特商法表記・プライバシーポリシーを検索対象として取り込んだ索引(第64課題)。

    内容は起動後に変わらない静的な文書なので、マイグレーション確認(_run_migrations_once)
    と同じくst.cache_resourceでプロセス内に1回だけ構築する。"""
    index = rag.RagIndex()
    index.add_document("利用規約", legal.TERMS_TEXT)
    index.add_document("特定商取引法に基づく表記", legal.TOKUSHOHO_TEXT)
    index.add_document("プライバシーポリシー", legal.PRIVACY_TEXT)
    return index


@st.cache_data(ttl=5)
def _cached_list_memos(owner):
    """db.list_memos()のキャッシュ付きラッパー(第62課題)。

    Streamlitはユーザーが何を操作しても(1文字入力するだけでも)スクリプト全体を
    再実行するため、ログイン中はこれが最も高頻度に呼ばれる読み取りだった
    (実測: 本番相当データで5回の操作=5回のDB問い合わせが、キャッシュ有りだと
    実質1回になり、所要時間は約78%減)。

    ttl=5の短い秒数にしているのは、自分のメモ一覧は変化が多く、長く使い回すと
    古い表示のまま固定されてしまうため。それでも書き込み(追加/編集/お気に入り/
    削除)の直後はこのキャッシュを明示的にclear()しているので、自分の変更が
    最大5秒待たされて見えなくなることはない。

    st.cache_dataは引数(owner)ごとに別エントリでキャッシュするため、
    他人のメモ一覧を誤って返してしまうことはない(実測で確認済み)。
    """
    return db.list_memos(owner)


def _ai_rate_limit_ok(action):
    """第76課題(リファクタリング): カテゴリー提案・RAG質問・エージェント実行の
    3箇所で、ほぼ同じレート制限チェック(第72課題)がそのままコピペされていたのを
    1つにまとめた。動きは変えていない — 上限に達していなければ呼び出しを記録して
    Trueを返し、達していれば警告を出してFalseを返すだけ。

    呼び出し側は `elif _ai_rate_limit_ok("対象のaction名"):` の形で使う。
    """
    if (
        audit.recent_count(action, AI_FEATURE_RATE_WINDOW_MINUTES, username=st.session_state.username)
        >= AI_FEATURE_RATE_LIMIT
    ):
        st.warning(
            f"短時間に呼び出しすぎです。{AI_FEATURE_RATE_WINDOW_MINUTES}分ほど時間をおいてください"
            "(意図しないAPI費用を防ぐための制限です)。"
        )
        return False
    audit.log_action(st.session_state.username, action)
    return True


def show_flash():
    if "flash_message" in st.session_state:
        if st.session_state.get("flash_is_error"):
            st.error(st.session_state.flash_message)
        else:
            st.success(st.session_state.flash_message)
        del st.session_state["flash_message"]
        st.session_state.pop("flash_is_error", None)


def show_verify_screen(token):
    success, message = auth.verify_email(token)
    st.session_state.flash_message = message
    st.session_state.flash_is_error = not success
    st.query_params.clear()
    st.rerun()


def show_reset_screen(token):
    st.title("📝 入力保存アプリ")
    st.subheader("新しいパスワードを設定")

    with st.form("reset_form"):
        new_password = st.text_input("新しいパスワード", type="password", key="reset_password")
        confirm = st.text_input("新しいパスワード(確認)", type="password", key="reset_password_confirm")
        submitted = st.form_submit_button("パスワードを再設定する", use_container_width=True)

    if submitted:
        if new_password.strip() == "":
            st.warning("パスワードを入力してください")
        elif len(new_password) < 8:
            st.warning("パスワードは8文字以上にしてください")
        elif new_password != confirm:
            st.warning("パスワードが一致しません")
        else:
            success, message = auth.reset_password(token, new_password)
            if success:
                st.session_state.flash_message = message
                st.query_params.clear()
                st.rerun()
            else:
                st.error(message)

    st.stop()


def check_login():
    if st.session_state.username:
        return

    show_flash()

    st.title("📝 入力保存アプリ")

    tab_login, tab_signup = st.tabs(["ログイン", "新規登録"])

    with tab_login:
        with st.form("login_form"):
            username = st.text_input("ユーザー名", key="login_username")
            password = st.text_input("パスワード", type="password", key="login_password")
            submitted = st.form_submit_button("ログイン", use_container_width=True)

        if submitted:
            user, error = auth.authenticate(username, password)
            if user:
                st.session_state.username = user["username"]
                st.session_state.role = user["role"]
                st.rerun()
            else:
                st.error(error)

        with st.expander("パスワードを忘れた方はこちら"):
            with st.form("forgot_form"):
                email = st.text_input("登録したメールアドレス", key="forgot_email")
                forgot_submitted = st.form_submit_button("再設定メールを送る", use_container_width=True)
            if forgot_submitted:
                if email.strip() == "":
                    st.warning("メールアドレスを入力してください")
                else:
                    message = auth.request_password_reset(email.strip())
                    st.success(message)

    with tab_signup:
        with st.form("signup_form"):
            new_username = st.text_input("ユーザー名", key="signup_username")
            new_email = st.text_input("メールアドレス", key="signup_email")
            new_password = st.text_input("パスワード(8文字以上)", type="password", key="signup_password")
            signup_submitted = st.form_submit_button("登録する", use_container_width=True)

        if signup_submitted:
            if not new_username.strip() or not new_email.strip() or not new_password.strip():
                st.warning("すべて入力してください")
            elif len(new_password) < 8:
                st.warning("パスワードは8文字以上にしてください")
            else:
                success, message = auth.create_user(
                    new_username.strip(), new_email.strip(), new_password
                )
                if success:
                    st.success(message)
                else:
                    st.error(message)

    st.divider()
    st.caption(
        "[利用規約](?terms=1) ｜ [特定商取引法に基づく表記](?tokushoho=1) ｜ [プライバシーポリシー](?privacy=1)"
    )

    st.stop()


def show_legal_screen(title, text):
    st.title("📝 入力保存アプリ")
    st.subheader(title)
    st.markdown(text)
    st.divider()
    if st.button("← ログイン画面に戻る"):
        st.query_params.clear()
        st.rerun()
    st.stop()


def show_checkout_result():
    if "checkout_success" in st.query_params:
        session_id = st.query_params.get("session_id")
        success, message = billing.confirm_checkout(session_id)
        st.session_state.flash_message = message
        st.session_state.flash_is_error = not success
    elif "checkout_cancel" in st.query_params:
        st.session_state.flash_message = "アップグレードをキャンセルしました"
        st.session_state.flash_is_error = False
    st.query_params.clear()
    st.rerun()


# メール確認・パスワード再設定・決済結果・法務ページのリンクは、ログイン前でも処理する
if "verify" in st.query_params:
    show_verify_screen(st.query_params["verify"])
elif "reset" in st.query_params:
    show_reset_screen(st.query_params["reset"])
elif "checkout_success" in st.query_params or "checkout_cancel" in st.query_params:
    show_checkout_result()
elif "terms" in st.query_params:
    show_legal_screen("利用規約", legal.TERMS_TEXT)
elif "tokushoho" in st.query_params:
    show_legal_screen("特定商取引法に基づく表記", legal.TOKUSHOHO_TEXT)
elif "privacy" in st.query_params:
    show_legal_screen("プライバシーポリシー", legal.PRIVACY_TEXT)

check_login()
show_flash()


col_title, col_logout = st.columns([5, 1])
col_title.title("📝 入力保存アプリ")
if col_logout.button("ログアウト", use_container_width=True):
    st.session_state.username = None
    st.session_state.role = None
    st.session_state.editing_id = None
    st.session_state.pop("checkout_url", None)
    st.session_state.pop("new_api_token", None)
    st.rerun()
st.caption(f"ログイン中: {st.session_state.username} さん")

if st.session_state.role == "admin":
    with st.expander("🛠️ 管理者ダッシュボード"):
        stats = auth.admin_stats()
        col1, col2 = st.columns(2)
        col1.metric("登録ユーザー数", stats["user_count"])
        col2.metric("全体の保存件数", stats["memo_count"])

        st.caption("🩺 本番の稼働状況")
        fetch_failed = False
        try:
            # GitHub Actionsへの実際の問い合わせは初回だけ(1〜2秒かかる)。
            # Streamlitは画面上のどこを操作してもこのブロックごと再実行されるため、
            # キャッシュ無しだと管理者がクリックするたびに毎回GitHubへ問い合わせて画面全体が固まっていた。
            # 60秒だけ結果を使い回すことで、2回目以降はほぼ一瞬で返るようにした。
            with st.spinner("稼働状況を取得中..."):
                summary = _cached_uptime_summary()
        except Exception as e:
            # 第53課題: 以前はここで例外を握りつぶし、失敗が完全に見えなくなっていた
            # (画面上は「まだ監視データがありません」としか出ず、GitHub APIが本当に
            # 落ちているのか、ただ未取得なのかを区別できなかった)。
            # 監査ログに残すことで、少なくとも「気づける」状態にする。
            summary = None
            fetch_failed = True
            audit.log_action(None, "uptime_summary_failed", detail=str(e)[:200])
        if fetch_failed:
            st.caption("⚠️ 稼働状況の取得に失敗しました(下の監査ログに記録済み)")
        elif summary is None:
            st.caption("まだ監視データがありません")
        else:
            status_icon = "✅" if summary["meets_slo"] else "⚠️"
            st.metric(
                f"{status_icon} 稼働率(直近{summary['total']}回の死活監視)",
                f"{summary['percentage']:.1f}%",
                help=f"目標SLO: {summary['slo_target']}%以上",
            )
            # 第66課題: 「なるべく落ちないように」ではなく、月に何分まで落ちてよいかを
            # 具体的な数字(エラーバジェット)で見せる。
            budget = ops.error_budget_status(summary)
            budget_icon = "🔴" if budget["over_budget"] else "🟢"
            st.caption(
                f"{budget_icon} エラーバジェット(直近{budget['window_days']}日換算): "
                f"残り{budget['remaining_minutes']:.0f}分 / {budget['budget_minutes']:.0f}分中"
                f"(死活監視の失敗1回を{ops.CHECK_INTERVAL_MINUTES}分のダウンタイムとみなした概算)"
            )

        st.caption("📈 システム障害件数(直近24時間、可観測性)")
        failure_counts = audit.system_failure_counts()
        total_failures = sum(failure_counts.values())
        if total_failures == 0:
            st.caption("記録なし")
        else:
            col_a, col_b = st.columns(2)
            col_a.metric("メール送信失敗", failure_counts["email_send_failed"])
            col_b.metric("稼働状況取得失敗", failure_counts["uptime_summary_failed"])

        st.caption("👥 顧客一覧")
        customer_query = st.text_input(
            "ユーザー名で絞り込み(完全一致なら一発、部分一致なら絞り込み)",
            placeholder="ユーザー名の一部、または完全なユーザー名を入力",
            key="customer_query",
        )
        customers = auth.list_customers()
        query = customer_query.strip()
        if query:
            # ユーザー数が増えても、完全一致は辞書でO(1)。部分一致だけO(n)の絞り込みに回す。
            customers_by_username = {c["username"]: c for c in customers}
            exact = customers_by_username.get(query)
            if exact is not None:
                customers = [exact]
            else:
                customers = [c for c in customers if query.lower() in c["username"].lower()]
        st.dataframe(customers, use_container_width=True, hide_index=True)

        st.caption("📋 直近の監査ログ")
        for entry in audit.recent_entries(20):
            who = entry["username"] or "(不明)"
            when = entry["created_at"].strftime("%Y-%m-%d %H:%M")
            detail = f" ({entry['detail']})" if entry["detail"] else ""
            st.text(f"{when}  {who}  {entry['action']}{detail}")

        st.caption("📚 資料Q&A(RAG) — 利用規約・特商法表記・プライバシーポリシーについて質問する")
        rag_question = st.text_input(
            "質問を入力",
            placeholder="例: 支払いが遅れたらどうなりますか",
            key="rag_question",
            max_chars=MAX_AI_QUESTION_LENGTH,
        )
        if st.button("質問する", key="ask_rag"):
            if not rag_question.strip():
                st.warning("質問を入力してください")
            elif _ai_rate_limit_ok("ai_rag_question"):
                try:
                    result = rag.answer_question(
                        os.environ.get("ANTHROPIC_API_KEY", ""),
                        _legal_rag_index(),
                        rag_question.strip(),
                    )
                except rag.RagAnswerError as e:
                    # 検索(根拠探し)自体は成功しても、文章化(AI呼び出し)だけ失敗することがある。
                    # その場合も管理画面全体は止めず、ここだけエラーを出す。
                    st.warning(f"回答を生成できませんでした: {e}")
                else:
                    st.write(result["answer"])
                    if result["sources"]:
                        st.caption("🔍 根拠(この回答が基づいた資料)")
                        for s in result["sources"]:
                            st.caption(f"・{s['title']}(一致度 {s['score']:.2f})")

        st.caption(
            "🤖 サポート回答ドラフト・エージェント(第65課題) — "
            "調べる→まとめる→保存する、を自律的に行う。顧客へは自動送信しない"
        )
        agent_question = st.text_input(
            "顧客からの質問を入力",
            placeholder="例: 返品はできますか",
            key="agent_question",
            max_chars=MAX_AI_QUESTION_LENGTH,
        )
        if st.button("エージェントを実行する", key="run_support_agent"):
            if not agent_question.strip():
                st.warning("質問を入力してください")
            elif _ai_rate_limit_ok("ai_agent_run"):
                with st.spinner("調べて→まとめています..."):
                    agent_result = support_agent.run_agent(
                        os.environ.get("ANTHROPIC_API_KEY", ""),
                        _legal_rag_index(),
                        agent_question.strip(),
                    )
                evaluation = agent_result["evaluation"]
                if evaluation["passed"]:
                    st.success(f"✅ 合格(スコア{evaluation['score']}点)")
                else:
                    st.warning(f"⚠️ 要レビュー(スコア{evaluation['score']}点)")
                st.write(agent_result["answer"] or "(回答を生成できませんでした)")
                st.caption(
                    f"{evaluation['reason']} ／ 検索回数: {agent_result['search_attempts']}回"
                )
                if agent_result["sources"]:
                    st.caption("🔍 根拠")
                    for s in agent_result["sources"]:
                        st.caption(f"・{s['title']}")
                st.caption(
                    f"ドラフトID {agent_result['draft_id']} として保存しました"
                    "(このまま顧客に送られることはありません。下の一覧で確認できます)"
                )

        recent_drafts = support_agent.list_recent_drafts(limit=5)
        if recent_drafts:
            st.caption("📋 直近のドラフト(要レビュー含む)")
            st.dataframe(
                [
                    {
                        "質問": d["question"],
                        "スコア": d["score"],
                        "合格": d["passed"],
                        "検索回数": d["search_attempts"],
                        "作成日時": d["created_at"].strftime("%Y-%m-%d %H:%M"),
                    }
                    for d in recent_drafts
                ],
                use_container_width=True,
                hide_index=True,
            )

account = billing.get_account_summary(st.session_state.username)
plan = account["plan"]
subscription_status = account["subscription_status"]
count = account["monthly_count"]
at_limit = plan == "free" and count >= billing.FREE_MEMO_LIMIT

if subscription_status == "past_due":
    st.warning("⚠️ お支払いに失敗しています。カード情報をご確認ください。しばらくはProのままご利用いただけます。")

if plan == "pro":
    st.caption(f"プラン: Pro(無制限) ・今月{count}件")
    if st.button("解約する", key="cancel_subscription"):
        success, message = billing.cancel_subscription(st.session_state.username)
        st.session_state.flash_message = message
        st.session_state.flash_is_error = not success
        st.rerun()
else:
    st.caption(f"プラン: Free(月{billing.FREE_MEMO_LIMIT}件まで) ・今月{count}件")

with st.expander("🔑 APIトークン(/api/memos で自分のメモを取得する用)"):
    st.caption(
        "発行すると、その場に表示されたときだけ全文が見えます(再表示はできません)。"
        "再発行すると古いトークンは即座に無効になります。"
    )
    if st.button("新しいトークンを発行する", key="generate_api_token"):
        st.session_state.new_api_token = auth.generate_api_token(st.session_state.username)
    if "new_api_token" in st.session_state:
        st.code(st.session_state.new_api_token, language=None)
        st.caption(f"使い方: `Authorization: Bearer <上のトークン>` を付けて `GET /api/memos` を呼ぶ")

my_data = _cached_list_memos(st.session_state.username)

if not my_data:
    # 第90課題: 以前はこの案内が「保存した一覧」の下(=フォームより後)にあり、
    # 初めての人がフォームに何を書けばいいか迷っている時には目に入らなかった。
    # フォームの直前に移動し、最初に読んでもらえるようにする。
    st.info(
        "👋 **はじめての方へ**\n\n"
        "1. 下の「内容を入力してください」に書きたいことを入力して「保存」を押してみましょう\n"
        "2. カテゴリーを付けたり、検索・並び替えで見返しやすく整理できます\n"
        "3. 月5件を超えたらProプランで無制限に保存できるようになります"
    )

# ① フォーム
with st.form("add_form", clear_on_submit=True):
    text = st.text_input("内容を入力してください", placeholder="例: 牛乳を買う、資料を見直す")
    category = st.text_input("カテゴリー(任意)", placeholder="例: 仕事、アイデア、TODO")
    submitted = st.form_submit_button("保存", use_container_width=True)

if submitted:
    if text.strip() == "":
        st.warning("何か入力してください")
    elif len(text) > MAX_TEXT_LENGTH:
        st.error(f"内容が長すぎます(最大{MAX_TEXT_LENGTH}文字、今は{len(text)}文字)。短くして保存してください。")
    elif len(category) > MAX_CATEGORY_LENGTH:
        st.error(f"カテゴリーが長すぎます(最大{MAX_CATEGORY_LENGTH}文字、今は{len(category)}文字)。短くして保存してください。")
    elif at_limit:
        st.warning(f"Freeプランは月{billing.FREE_MEMO_LIMIT}件までです。Proにアップグレードすると無制限になります。")
    else:
        # ② 保存
        db.insert_memo(
            st.session_state.username, text, category.strip(), datetime.date.today().isoformat()
        )
        _cached_list_memos.clear()
        st.success(f"保存しました: {text}")

if at_limit:
    # Stripeへの問い合わせを毎回の再描画で行わないよう、セッション内でキャッシュする
    if "checkout_url" not in st.session_state:
        st.session_state.checkout_url = billing.create_checkout_session(
            st.session_state.username, os.environ.get("APP_BASE_URL", "").rstrip("/")
        )
    st.link_button(
        "⭐ Proにアップグレード(月額500円)",
        st.session_state.checkout_url,
        use_container_width=True,
    )

st.divider()

# 第98課題(AIプロダクト実戦): 「自分のメモに聞く」。既存のRAG・エージェントは管理画面の中に
# しか無く一般ユーザーは使えなかったため、利用者の一番の困りごと「どのメモに書いたっけ?」に
# 効くAI機能を、一般ユーザーの画面に置く。安全ガードの中身はmemo_rag.pyを参照。
if my_data:
    with st.expander("💬 メモに聞く(AI) — 書いたことを、言葉で聞いて探せます"):
        memo_question = st.text_input(
            "質問",
            placeholder="例: 歯医者の予約いつだっけ? / 買わなきゃいけない日用品は?",
            key="memo_question",
            max_chars=MAX_AI_QUESTION_LENGTH,
        )
        if st.button("聞く", key="ask_my_memos"):
            if not memo_question.strip():
                st.warning("質問を入力してください")
            elif _ai_rate_limit_ok("ai_memo_question"):
                try:
                    with st.spinner("あなたのメモを探しています..."):
                        # 安全ガード①: 渡すのは必ずログイン中の本人のメモだけ(テナント越境ゼロ)
                        memo_answer = memo_rag.ask_my_memos(
                            os.environ.get("ANTHROPIC_API_KEY", ""),
                            my_data,
                            memo_question.strip(),
                        )
                except memo_rag.MemoRagError as e:
                    st.warning(f"回答を作れませんでした。時間をおいてもう一度お試しください({e})")
                else:
                    if memo_answer["found"]:
                        st.success(memo_answer["answer"])
                        st.caption("🔍 根拠にしたメモ(AIの答えが正しいか、ここで確かめられます)")
                        for memo in memo_answer["citations"]:
                            label = " ・".join(p for p in (memo["date"], memo["category"]) if p)
                            with st.container(border=True):
                                # st.text: メモ本文をMarkdownとして解釈させない(リンク等に化けさせない)
                                st.text(memo["text"])
                                if label:
                                    st.caption(label)
                    else:
                        st.info(memo_answer["answer"])
                    if memo_answer["dropped_ids"]:
                        # AIが存在しない根拠を挙げた=でっち上げの兆候。画面には出さず記録だけ残す
                        audit.log_action(
                            st.session_state.username,
                            "ai_memo_citation_dropped",
                            detail=str(memo_answer["dropped_ids"])[:200],
                        )

# ③ 一覧
st.subheader("保存した一覧")

# 第74課題: 自分の手で考えた手順をそのままコードにしたもの。
# ①箱(favorite_count)を用意する(最初は0) → ②メモを一件ずつ確認する →
# ③もしお気に入りだったら箱を1増やす → ④最後に箱の数を表示する
favorite_count = 0
for item in my_data:
    if item["is_favorite"]:
        favorite_count += 1

st.caption(f"現在 {len(my_data)} 件保存されています(うちお気に入り {favorite_count} 件)")

search_query = st.text_input("🔍 キーワードで検索", placeholder="検索したい文字を入力", key="search_query")

col_sort, col_category = st.columns(2)
sort_order = col_sort.radio(
    "並び順", ["新しい順", "古い順"], horizontal=True, label_visibility="collapsed", key="sort_order"
)
categories = sorted({item["category"] for item in my_data if item["category"]})
category_filter = col_category.selectbox(
    "カテゴリーで絞り込み", ["すべて"] + categories, label_visibility="collapsed", key="category_filter"
)

visible_data = my_data
if search_query.strip():
    visible_data = [item for item in visible_data if search_query.strip().lower() in item["text"].lower()]
if category_filter != "すべて":
    visible_data = [item for item in visible_data if item["category"] == category_filter]
visible_data = sorted(visible_data, key=lambda item: item["id"], reverse=(sort_order == "新しい順"))

# 検索・絞り込み・並び替えの条件が変わったら、表示件数を最初の状態に戻す
# (前の検索で「もっと見る」を押した状態のまま、別の検索結果が大量表示されるのを防ぐ)
current_filters = (search_query, category_filter, sort_order)
if st.session_state.get("_visible_data_filters") != current_filters:
    st.session_state._visible_data_filters = current_filters
    st.session_state.visible_limit = MEMO_PAGE_SIZE

page_data = visible_data[: st.session_state.visible_limit]

if my_data and not visible_data:
    st.write("検索結果が見つかりませんでした")

for item in page_data:
    with st.container(border=True):
        if st.session_state.editing_id == item["id"]:
            # ④ 編集中: 入力欄を表示し、保存し直せるようにする
            new_text = st.text_input(
                "編集", value=item["text"], key=f"edit_{item['id']}", label_visibility="collapsed"
            )
            new_category = st.text_input(
                "カテゴリー", value=item["category"], key=f"edit_category_{item['id']}"
            )
            col1, col2 = st.columns(2)
            if col1.button("💾 保存", key=f"save_{item['id']}", use_container_width=True):
                if new_text.strip() == "":
                    st.warning("何か入力してください")
                elif len(new_text) > MAX_TEXT_LENGTH:
                    st.error(f"内容が長すぎます(最大{MAX_TEXT_LENGTH}文字、今は{len(new_text)}文字)。短くして保存してください。")
                elif len(new_category) > MAX_CATEGORY_LENGTH:
                    st.error(f"カテゴリーが長すぎます(最大{MAX_CATEGORY_LENGTH}文字、今は{len(new_category)}文字)。短くして保存してください。")
                else:
                    db.update_memo(
                        item["id"], st.session_state.username, new_text, new_category.strip()
                    )
                    _cached_list_memos.clear()
                    st.session_state.editing_id = None
                    st.rerun()
            if col2.button("✖️ キャンセル", key=f"cancel_{item['id']}", use_container_width=True):
                st.session_state.editing_id = None
                st.rerun()
        else:
            # 第91課題: 第90課題で編集・削除・AI提案に文字ラベルを足したところ、
            # スマホ幅ではst.columnsが自動で縦積みになり、1件のメモが5段に伸びて
            # 縦スクロールが大幅に増えることが分かった(ローカルで実機幅を再現して確認済み)。
            # 使用頻度の低い3つを「⋯」ポップオーバーにまとめ、スマホでの縦の高さを
            # 2段(お気に入り・その他)まで戻す。ラベルはポップオーバーの中でそのまま残す。
            # 第92課題: col2の幅を少し広げたのは、⭐ボタンに次の行でラベルを足したため。
            col1, col2, col_more = st.columns([4, 1.6, 1])
            col1.write(item["text"])
            meta = []
            if item["date"]:
                meta.append(f"📅 {item['date']}")
            if item["category"]:
                meta.append(f"🏷️ {item['category']}")
            if meta:
                # 第92課題: st.captionは文字を60%の薄さで表示するため、実測で
                # コントラスト比3.68:1(WCAG AAが求める4.5:1未満)だった。
                # 日付・カテゴリーは装飾ではなく実際の情報なので、st.writeに変えて
                # 地の文と同じ濃さ(コントラスト比12.5:1)で読めるようにする。
                col1.write(" ｜ ".join(meta))
            new_comment = col1.text_input(
                "ひとことコメント",
                value=item["comment"],
                key=f"comment_{item['id']}",
                label_visibility="collapsed",
                placeholder="ひとことコメントを書く",
                max_chars=MAX_COMMENT_LENGTH,
            )
            if col1.button("💬 コメントを保存", key=f"save_comment_{item['id']}"):
                db.set_comment(item["id"], st.session_state.username, new_comment)
                _cached_list_memos.clear()
                st.rerun()
            # 第92課題: help=のツールチップは見た目には出るが、実機確認したところ
            # ボタンのaria-label/titleには反映されず、画面読み上げソフトには伝わらない。
            # ボタンの文字そのものにラベルを入れて、読み上げでも意味が分かるようにする。
            fav_label = "⭐ お気に入り" if item["is_favorite"] else "☆ お気に入り"
            if col2.button(fav_label, key=f"fav_{item['id']}", help="お気に入りの追加・解除"):
                db.set_favorite(item["id"], st.session_state.username, not item["is_favorite"])
                _cached_list_memos.clear()
                st.rerun()
            with col_more.popover("⋯", help="編集・削除・AI提案"):
                if st.button("✏️ 編集", key=f"edit_btn_{item['id']}", use_container_width=True):
                    st.session_state.editing_id = item["id"]
                    st.rerun()
                if st.button("🗑️ 削除", key=f"del_{item['id']}", use_container_width=True):
                    # ④ 削除
                    db.delete_memo(item["id"], st.session_state.username)
                    _cached_list_memos.clear()
                    st.rerun()
                if not item["category"]:
                    # 第63課題: AIをチャットの外で機能として使う。カテゴリー未入力のメモに対して、
                    # 既存のカテゴリー一覧と一貫性のある提案をAIにさせる。呼び出しはこのボタンを
                    # 押したときだけ(自動実行にしない)なので、意図しないAPIコストは発生しない。
                    if st.button("✨ AI提案", key=f"ai_category_{item['id']}", use_container_width=True):
                        # 第72課題: 第67課題の脅威モデルで「ボタン連打によるコスト爆発」を
                        # ⚠️未対策として洗い出していた。この機能はメモの件数分ボタンが並ぶ
                        # (=連打されやすい)ため、特にレート制限の効果が大きい。
                        if _ai_rate_limit_ok("ai_category_suggest"):
                            api_key = os.environ.get("ANTHROPIC_API_KEY", "")
                            try:
                                suggestion = ai_category.suggest_category(api_key, item["text"], categories)
                            except ai_category.AiCategorySuggestionError as e:
                                # AIの提案はあくまで下書き。失敗してもメモ保存自体には影響しない
                                # (ユーザーは今まで通り✏️で手でカテゴリーを付けられる)。
                                st.warning(f"カテゴリーを提案できませんでした: {e}")
                            else:
                                db.update_memo(item["id"], st.session_state.username, item["text"], suggestion)
                                _cached_list_memos.clear()
                                st.session_state.flash_message = f"AIがカテゴリーを提案しました: {suggestion}(違う場合は✏️編集で直せます)"
                                st.session_state.flash_is_error = False
                                st.rerun()

if len(visible_data) > len(page_data):
    remaining = len(visible_data) - len(page_data)
    if st.button(
        f"もっと見る(さらに{min(MEMO_PAGE_SIZE, remaining)}件)",
        use_container_width=True,
    ):
        st.session_state.visible_limit += MEMO_PAGE_SIZE
        st.rerun()

st.divider()

# ⑤ CSVエクスポート(Pro限定の機能ゲート)
if plan == "pro":
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["id", "text", "category", "date", "is_favorite"])
    for item in my_data:
        writer.writerow(
            [item["id"], item["text"], item["category"], item["date"], item["is_favorite"]]
        )
    st.download_button(
        "📥 CSVでエクスポート",
        data=buffer.getvalue().encode("utf-8-sig"),
        file_name="memos.csv",
        mime="text/csv",
        use_container_width=True,
    )
else:
    st.caption("🔒 CSVエクスポートはProプラン限定の機能です")

st.divider()

# 第97課題(一人で最後まで通す・一気通貫): 実在の課題「クロードコード部の各課題を、
# PR・成果物リンクと一緒に検索・一覧できない」を解決する学習ログ機能。
# 要件: ①課題番号・タイトル・実施日・PR URL・成果物URL・ひとことメモを登録できる
#       ②一覧表示 ③課題番号やタイトルで検索できる
# 要件外(今回のスコープ外): GitHub/Artifactからの自動取り込み、他ユーザーとの共有
with st.expander("📚 学習ログ(クロードコード部の記録)"):
    with st.form("add_lesson_form", clear_on_submit=True):
        col_num, col_date = st.columns(2)
        lesson_number = col_num.number_input(
            "課題番号", min_value=1, step=1, value=1, key="lesson_number_input"
        )
        completed_date = col_date.text_input(
            "実施日(任意)", placeholder="例: 2026-12-06", key="lesson_date_input"
        )
        lesson_title = st.text_input(
            "タイトル", placeholder="例: スケールとAIの復習", key="lesson_title_input"
        )
        pr_url = st.text_input(
            "PRのURL(任意)", placeholder="https://github.com/.../pull/...", key="lesson_pr_url_input"
        )
        artifact_url = st.text_input(
            "成果物URL(任意)",
            placeholder="https://claude.ai/artifact/...",
            key="lesson_artifact_url_input",
        )
        lesson_note = st.text_input(
            "ひとことメモ(任意)", max_chars=MAX_COMMENT_LENGTH, key="lesson_note_input"
        )
        lesson_submitted = st.form_submit_button("記録する", use_container_width=True)

    if lesson_submitted:
        if not lesson_title.strip():
            st.warning("タイトルを入力してください")
        else:
            db.insert_lesson(
                st.session_state.username,
                int(lesson_number),
                lesson_title.strip(),
                completed_date.strip(),
                pr_url.strip(),
                artifact_url.strip(),
                lesson_note.strip(),
            )
            st.success(f"第{int(lesson_number)}課題を記録しました")
            st.rerun()

    lessons = db.list_lessons(st.session_state.username)
    lesson_query = st.text_input(
        "🔍 課題番号・タイトルで検索", placeholder="例: 97 や スケール", key="lesson_query"
    )
    if lesson_query.strip():
        q = lesson_query.strip().lower()
        lessons = [
            item
            for item in lessons
            if q in str(item["lesson_number"]) or q in item["title"].lower()
        ]

    if not lessons:
        st.caption("まだ記録がありません。上のフォームから登録してみましょう。")
    for item in lessons:
        with st.container(border=True):
            st.write(f"第{item['lesson_number']}課題: {item['title']}")
            meta = []
            if item["completed_date"]:
                meta.append(f"📅 {item['completed_date']}")
            if item["note"]:
                meta.append(f"💬 {item['note']}")
            if meta:
                st.caption(" ｜ ".join(meta))
            links = []
            if item["pr_url"]:
                links.append(f"[PR]({item['pr_url']})")
            if item["artifact_url"]:
                links.append(f"[成果物]({item['artifact_url']})")
            if links:
                st.markdown(" ｜ ".join(links))
            if st.button("🗑️ 削除", key=f"del_lesson_{item['id']}"):
                db.delete_lesson(item["id"], st.session_state.username)
                st.rerun()
