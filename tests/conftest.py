"""テスト全体で使う共通の準備（フィクスチャ）。

conftest.py は、pytest が自動で読み込むファイル。
テストを集める前に読み込まれ、ここで定義したフィクスチャは、
同じフォルダ（tests/）とその下のテストファイルすべてで使える。

- フィクスチャ（@pytest.fixture を付けた関数）は、import しなくても、テスト関数の引数に
  同じ名前を書くだけで使える。pytest がテストの前に呼び、戻り値を引数に渡す。
- フィクスチャ同士も、引数に名前を書けば使える（app フィクスチャは make_app を使う）。
  pytest は引数をたどって、必要なフィクスチャを依存される側から順に作る
  （client → app → make_app なら、make_app → app → client の順）。
- フィクスチャはテストごとに作り直されるので、あるテストの状態は次のテストに残らない
  （スコープを指定していないので、既定の function スコープ）。
  1つのテストの中では、同じフィクスチャは1回だけ作られ、使う側すべてに同じ値が渡る。
- 後片付けが必要なフィクスチャは、return ではなく yield で値を渡す（make_app・app_ctx）。
  yield の前が準備、後ろが後片付けで、pytest は次の順に動かす。
    1. next() で yield まで実行し、yield した値をテストの引数に渡す
    2. テストを実行する
    3. もう一度 next() を呼び、yield の後ろを最後まで実行する
  3 はテストとは別の段階（teardown）なので、テストが失敗しても実行される。
  yield より前で例外が出たときは、値が渡らないので、後片付けも実行されない。
  テストで起きた例外はフィクスチャの中には送られない（3 はただの next()）。
  後片付けは準備の逆順に行われる（make_app の後片付けは、app・client より後）。
- 補助関数（get_csrf_token・create_user・login）と定数は、普通に import して使う。
  tests/__init__.py があるので tests はパッケージになり、pytest がプロジェクト直下を
  sys.path に入れる。そのため from tests.conftest import ... と書ける。
  pytest もこのファイルを tests.conftest という名前で読み込むので、
  テストファイルから import しても、同じモジュールが使われる（2回読み込まれない）。

フィクスチャ同士の関係は docs/05.md、後片付けで接続を閉じる理由は docs/04.md。
"""

import re
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from flask import Flask
from flask.testing import FlaskClient
from werkzeug.test import TestResponse

from fl_demonstro import create_app
from fl_demonstro.accounts.models import User
from fl_demonstro.config import Config, TestingConfig
from fl_demonstro.extensions import db

# make_app フィクスチャが返す関数の型（設定クラスを受け取り、アプリを返す）
# type[Config] は、Config のインスタンスではなくクラスそのもの（子クラスも含む）。
# TestingConfig や、テストの中で作る CSRFEnabledConfig などを渡せる。
# テストファイルが引数の型ヒントに使うので、名前を付けて1か所で定義している。
MakeApp = Callable[[type[Config]], Flask]


@pytest.fixture
def make_app() -> Iterator[MakeApp]:
    """テスト用のアプリを作る関数。アプリごとに空のデータベースを用意する。

    テストが受け取るのは、このフィクスチャ関数ではなく、中で作る _make_app。
    テストは、確かめたい設定クラスを渡して、1つのテストの中で何個でもアプリを作れる。
    設定を変えないテストは、これを使って作った app フィクスチャを使う。

    テストが終わったら、作ったアプリのデータベースを片付ける。
    engine.dispose() で接続を閉じないと、接続は GC に回収されるまで残り、
    そのとき ResourceWarning が出る（docs/04.md）。

    yield を含むのでジェネレーター関数になり、戻り値の型は Iterator[MakeApp]
    （yield するのは MakeApp 型の関数1つ）。
    yield が2つ以上あると、pytest は後片付けのときにエラーにする。
    """
    # このテストで作ったアプリ（後片付けのために覚えておく）
    # _make_app は外側のこのリストを閉包として持つので、テストが何回呼んでも、
    # 作ったアプリはすべてここに記録される。
    # フィクスチャはテストごとに呼ばれるので、リストもテストごとに新しくなる。
    apps: list[Flask] = []

    def _make_app(config_class: type[Config]) -> Flask:
        app = create_app(config_class)
        # モデルから直接テーブルを作る（マイグレーションは使わない。
        # マイグレーションが正しいかは test_migrations.py で別に確かめる）
        # Flask-SQLAlchemy は、current_app からエンジンを選ぶので、
        # アプリコンテキストの中で呼ぶ。
        # TestingConfig のデータベースはメモリ上の SQLite（sqlite:///:memory:）。
        # メモリ上の SQLite は接続ごとに別のデータベースになるが、
        # Flask-SQLAlchemy はメモリ上の SQLite には StaticPool（接続を1本だけ作り、
        # 使い回すプール）を使う。そのため、ここで作ったテーブルは、
        # with を抜けても、後のリクエストやほかの with app.app_context() から見える。
        with app.app_context():
            db.create_all()
        apps.append(app)
        return app

    # yield の前が準備、後ろが後片付け。yield した値（アプリを作る関数）がテストに渡る。
    # 後片付けは、テストが失敗しても実行される。
    # return にすると、関数がここで終わり、後片付けを書く場所がなくなる。
    yield _make_app

    # ここに戻るのは、テストと、このフィクスチャを使うほかのフィクスチャ
    # （app・client・app_ctx）の後片付けがすべて終わった後
    for app in apps:
        with app.app_context():
            # この with で開いたコンテキストのセッションを閉じる。
            # db.session はアプリコンテキストごとに別のセッションで、
            # テスト中に使ったセッションは、そのコンテキストを抜けたときに
            # Flask-SQLAlchemy が閉じている（teardown_appcontext）。
            # この時点ではまだセッションを使っていないので、実際には何もしない（念のため）。
            db.session.remove()
            # テーブルを消す。メモリ上のデータベースは次の dispose() で消えるので不要だが、
            # ファイルのデータベースを使う設定が渡されたときに、テーブルを残さないため
            db.drop_all()
            # プールが持っている接続を閉じる（in-memory の DB もここで消える）。
            # StaticPool は、使い終わって返された接続を閉じずに持ち続けるので、
            # 接続を閉じるのは dispose() だけ。
            db.engine.dispose()


@pytest.fixture
def app(make_app: MakeApp) -> Flask:
    """テスト用のアプリ（TestingConfig）。

    ほとんどのテストは設定を変えないので、すぐ使えるアプリを渡す。
    引数の make_app には、make_app フィクスチャが yield した _make_app が入る。

    アプリコンテキストは開きっぱなしにしない。開いたままだとリクエスト同士で
    g（Flask-Login のログイン中ユーザーや CSRF トークンの置き場所）が共有され、
    本番では起きない結果になってしまうため。
    Flask はリクエストを処理するとき、同じアプリのアプリコンテキストが
    すでに開いていれば、新しく作らずにそれを使う。そのため、テストがコンテキストを
    開いたままリクエストを送ると、どのリクエストも同じ g を使うことになる
    Flask-Login は、ログイン中のユーザーを g に入れ、g にあればセッションから
    読み直さない。そのため、ログインした後は、Cookie を持たない別のクライアントの
    リクエストでも、ログイン中として扱われてしまう。
    db.session もアプリコンテキストごとなので、同じセッションが使い回される。
    データベースを直接触るときは、その場で with app.app_context(): を使う。
    """
    # 後片付けは make_app フィクスチャがするので、ここでは作るだけ
    # （片付けるものがないので、yield ではなく return）
    return make_app(TestingConfig)


@pytest.fixture
def app_ctx(app: Flask) -> Iterator[Flask]:
    """アプリコンテキストを開いた状態にする（リクエストを送らないテスト用）。

    with の中で yield するので、テストの間はコンテキストが開いたままになり、
    テストが終わると with を抜けて閉じる。
    return app にすると、値を返したところで with を抜けてしまい、
    テストが始まる前にコンテキストが閉じる。

    モデルやパスワードの関数のように、db.session や current_app を使うものを、
    テストの中で with を書かずに直接呼べる（test_models.py・test_passwords.py）。
    開いたまま client でリクエストを送ると、app フィクスチャの説明のとおり g が
    共有されてしまうので、client と一緒には使わない。

    テストで例外が起きても、その例外はここには送られないので、
    with はいつもどおり抜けたものとして閉じる。
    閉じるときに Flask-SQLAlchemy がセッションを閉じる（コミットはしない）。
    """
    with app.app_context():
        yield app


@pytest.fixture
def client(app: Flask) -> FlaskClient:
    """テスト用のクライアント。サーバーを起動せずにリクエストを送れる。

    リクエストはネットワークを通らず、アプリ（WSGI アプリ）を直接呼んで処理される。
    同じクライアントで送ったリクエストの間では、Cookie（セッションなど）が引き継がれる。
    app.test_client() を呼ぶたびに Cookie の入れ物は別になるので、
    別のブラウザからのアクセスにしたいときは、もう1つクライアントを作る。
    リダイレクトはたどらない（follow_redirects=True を付けたときだけたどる）ので、
    302 の応答と Location ヘッダーをそのまま確かめられる。

    テストが app と client の両方を引数に書くと、client はその同じ app から作られる
    （1つのテストの中では app フィクスチャは1回だけ作られる）。
    そのため、create_user(app) で作ったユーザーで login(client) できる。
    """
    return app.test_client()


def get_csrf_token(html: str) -> str:
    """ページの HTML から CSRF トークン（合言葉）を取り出す。

    TestingConfig は CSRF 対策を切っているので、このトークンが要るのは、
    CSRF 対策を有効にしたアプリ（test_security.py の CSRFEnabledConfig など）だけ。
    CSRF 対策が切れていると、FlaskForm はトークンの欄を出さないので、
    フォームのページから取り出そうとすると、ここで失敗する。

    トークンはセッションに結びついている（元の値をセッションに入れ、
    それに署名したものをページに出している）。
    そのため、ページを GET したのと同じクライアントで POST するときだけ通る。
    """
    # <input ... name="csrf_token" ... value="トークン"> の value の中身を取り出す。
    # [^>]* は「同じタグの中の、ほかの属性」、([^"]+) が取り出す値。
    # name が value より前にあることを前提にしている。WTForms は属性を名前順に並べて
    # 出す（id・name・type・value）ので、フォームの欄はこの順になる。
    # 手で書いたログアウトのフォーム（partials/navbar.html）も name が先。
    # 1つのページにフォームが複数あっても、1回のリクエストの中ではトークンは同じ
    # （Flask-WTF が g に覚えておく）なので、最初に見つかったものを使えばよい。
    match = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', html)
    # 見つからなければ、ここでテストを失敗させる（文字列は失敗したときに表示される）
    assert match, "CSRF トークンが見つかりません"
    return match.group(1)


# サインアップのフォームに通る入力（パスワードはポリシーを満たし、確認欄と一致する）
# 1か所だけ変えたいテストは、{**VALID_SIGNUP, "password": "..."} のように
# 新しい辞書を作る。この辞書はテスト全体で1つしかないので、直接書き換えると、
# 後に実行されるテストにも変更が残る。
VALID_SIGNUP = {
    "username": "taro",
    "password": "correct-horse",
    "password_confirm": "correct-horse",
}

# テストで使うパスワード（create_user() と login() の既定値）
# VALID_SIGNUP から取るので、サインアップで作ったユーザーにも、
# create_user() で作ったユーザーにも、同じ login() でログインできる。
PASSWORD = VALID_SIGNUP["password"]


def create_user(app: Flask, username: str = "taro", password: str = PASSWORD) -> int:
    """データベースにユーザーを直接作り、その ID を返す。

    サインアップのフォームを通さないので、ログインなどのテストの準備に使う。
    ユーザー名は小文字で渡す（User モデルが確かめ、大文字が混ざると ValueError）。
    パスワードのハッシュ化は TestingConfig の最小の強さなので、速く終わる。
    """
    # set_password() は設定（ARGON2_*）を current_app から読むので、
    # アプリコンテキストの中で呼ぶ
    with app.app_context():
        user = User(username=username)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        # User オブジェクトではなく ID を返す。with を抜けるとセッションが閉じ、
        # オブジェクトの属性を読むとエラー（DetachedInstanceError）になることがあるため。
        # commit() するとオブジェクトの属性は期限切れになり（expire_on_commit）、
        # 次に読むときにデータベースから読み直す。セッションから外れた後は
        # 読み直せないので、まだ読み直していない属性を読むとエラーになる。
        # ID を返せば、使う側が自分のコンテキストで db.session.get(User, user_id) のように
        # 読み直したり、current_user.id と比べたりできる。
        return user.id


def login(
    client: FlaskClient,
    username: str = "taro",
    password: str = PASSWORD,
    **extra: Any,
) -> TestResponse:
    """ログインフォームを送信する。

    extra にはフォームに足す項目（remember="y" など）を渡す。
    query だけは特別で、URL に付ける文字（"?next=/..." など）として使う。

    リダイレクトはたどらないので、成功すると 302（Location はログイン後の行き先）、
    失敗すると 400（フォームを表示し直す）が返る。
    ログインしたかどうかは、同じ client のセッション Cookie に残る。
    CSRF 対策を有効にしたアプリでは、extra に csrf_token も渡す必要がある。
    """
    # query はフォームの項目ではないので、extra から取り出しておく
    # URL の後ろにそのままつなぐので、"?" から書く。
    query = extra.pop("query", "")
    # remember="y" は、チェックボックスにチェックしたときにブラウザが送る値
    # （WTForms の BooleanField は value="y" で表示し、"false" と空文字以外を True とみなす）
    return client.post(
        f"/accounts/login{query}",
        data={"username": username, "password": password, **extra},
    )
