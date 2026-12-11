"""自動テスト（pytest）のパッケージ。

このファイルには docstring しかなく、置いてあること自体に意味がある（3. を参照）。
ここには、uv run pytest を実行したときに pytest がどう動くかを、起きる順に書く。
フィクスチャの仕組み（渡され方・yield・後片付けの順番）は conftest.py に書いてある。

1. 起動
- 設定ファイルを探す。引数のパス（なければ今のフォルダ）から上へたどり、
  [tool.pytest.ini_options] のある pyproject.toml を見つける。
  そのフォルダ（プロジェクト直下）が rootdir になり、
  node ID や表示されるパスは rootdir から書かれる。
- addopts の "-ra --strict-markers" が、コマンドラインに書いたのと同じように付く。
  -ra は、最後の short test summary info に、成功以外（失敗・エラー・スキップなど）を
  1行ずつ並べる。
  --strict-markers は、登録していないマーク（@pytest.mark.xxx）をエラーにする。
  付けないと警告だけなので、書き間違えたマークが効かないまま気づかない。
- cache_dir に、前回の結果（失敗したテストの node ID など）を保存する。
  --lf（前回失敗したテストだけ実行する）などが、これを読む。
- インストールされているプラグインを、entry point から自動で読み込む。
  このプロジェクトでは pytest-cov で、CI の --cov はこのプラグインのオプション
  （.github/workflows/ci.yml。CI は --junitxml で結果の XML も書き出している）。
- testpaths のフォルダにある conftest.py を、テストを集める前に読み込む。

2. テストを集める（collection）
- 引数がなければ testpaths（tests/）の下を、引数があればそのパスだけを探す。
- python_files に合うファイル（test_*.py）を import する。
  import するとモジュールの一番上のコードが実行される
  （テスト用の設定クラスの定義や、config.py の import による SECRET_KEY の生成など）。
  node ID で1つのテストだけを選んで実行するときも、ファイル全体が import される。
- モジュールの中から、test で始まる関数と、Test で始まるクラスの中の
  test で始まるメソッドを集める。import してきた名前も調べられる。
  TestingConfig は Test で始まるのでクラスとして調べられるが、
  test で始まるメソッドがないので何も集まらない。
  __init__ を持つクラスは集められず、PytestCollectionWarning が出る。
- @pytest.mark.parametrize は、この段階で展開される。
  引数の組み合わせごとに別のテストになり、node ID の [] の中が組み合わせの ID になる
  （tests/test_config.py::test_get_config_by_name[development-DevelopmentConfig]）。
- テストは、ファイル名の順、ファイルの中では書いた順に並び、その順に実行される。
  フィクスチャはテストごとに作り直されるので、
  順番が変わっても結果が変わらないようにテストを書く。
- フィクスチャの定義も、この段階で登録される。テストの引数の名前は、
  テストモジュール → 同じフォルダの conftest.py → 親フォルダの conftest.py →
  プラグインと pytest 組み込み（monkeypatch・tmp_path など）の順に探し、
  最初に見つかったものを使う（同じ名前なら近いほうが勝つ）。
  どこにもない名前は、テストの準備のときに "fixture 'xxx' not found" のエラーになる。

3. テストファイルの import のしかた（このファイルがある理由）
- import mode は既定の prepend。テストファイルと conftest.py を import する前に、
  あるフォルダを sys.path の先頭に入れる。
- 入れるのは、ファイルのフォルダから上へたどって、最初に __init__.py がないフォルダ。
  tests/ にはこのファイルがあるので、tests/ ではなくプロジェクト直下が入り、
  テストファイルは tests.test_auth のように、パッケージ名つきで import される。
  conftest.py も tests.conftest になる。
- そのため、テストファイルから from tests.conftest import ... と書け、
  pytest が読み込んだのと同じモジュールが使われる（2回読み込まれない）。
- このファイルがないと、tests/ そのものが sys.path に入り、test_auth のような
  パッケージ名なしの名前で import される。pytest コマンドで実行すると、
  tests というパッケージは見つからないので from tests.conftest import は失敗する。
  また、別のフォルダに同じ名前のテストファイルがあると、モジュール名がぶつかって
  エラーになる。
- fl_demonstro を import できるのは、pytest ではなく uv のおかげ。
  uv がプロジェクトを editable モードで .venv に入れていて、
  site-packages の fl_demonstro.pth が src/ を sys.path に足している。

4. assert の書き換え（assertion rewriting）
- pytest は、テストファイルと conftest.py を import するとき、import フックで
  ソースを書き換え、assert 文を「失敗したら式の途中の値を表示する」コードに置き換える。
  そのため、assertEqual のような専用の関数を使わずに、ふつうの assert で
  "assert 400 == 302" のように実際の値が表示される
  （属性なら "where 400 = <TestResponse ...>.status_code" まで）。
- 書き換えた結果は、__pycache__ にふつうとは別の名前
  （conftest.cpython-315-pytest-9.2.0.pyc）で保存される。
- 書き換えるのはテストファイルと conftest.py だけ。
  src/ の assert は書き換えられないので、失敗しても値は表示されない。
  conftest.py の get_csrf_token() の assert は書き換えられる。

5. 1つのテストの実行
- テストごとに、setup → call → teardown の3段階で実行する。
  setup は、テストの引数に書いたフィクスチャ（と、それが使うフィクスチャ）を作る。
  call は、テスト関数を呼ぶ。例外が出なければ PASSED、出れば FAILED
  （assert の失敗は AssertionError という例外）。
  teardown は、フィクスチャの後片付け（yield の後ろ）を実行する。
- setup か teardown で例外が出ると、FAILED ではなく ERROR になる
  （テストの中身ではなく、準備か後片付けの問題）。
  teardown のエラーは "ERROR at teardown of ..." と表示され、
  テスト自体は通っていれば、passed と error の両方に数えられる。
- 1つのテストが失敗しても、残りのテストは続けて実行される。
- テスト中の print や標準エラー出力は pytest が取り込み、
  失敗したテストのぶんだけ "Captured stdout call" などとして表示する。
- テスト中に出た警告は記録され、最後に warnings summary として表示される。
  pyproject.toml の filterwarnings で、表示しない警告を決めている
  （Flask-Login が出す datetime.utcnow の DeprecationWarning）。
  DeprecationWarning と PendingDeprecationWarning は pytest が表示するようにするが、
  ResourceWarning は Python の既定どおり表示されない（docs/04.md）。

6. 結果
- 全部終わると、失敗とエラーの詳細（FAILURES・ERRORS）、warnings summary、
  short test summary info（-ra）、件数の順に表示する。
- 終了コードは、全部成功なら 0、失敗かエラーが1つでもあれば 1、
  テストが1つも集まらなければ 5。
  pre-commit の pre-push フック（uv run pytest）と CI は、0 以外のとき止まる。
"""
