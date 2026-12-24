# スライドの WebSocket 制御（agent-leader）

`agent-leader/` のスライドを、音声アシスタントなど外部から「次へ」「前へ」「N 枚目へ」と動かし、
将来は各スライドの説明（ナレーション）を自動で読み上げるための仕組みです。
公開ページ自体は何も変わらず、URL に `?ws=` を付けたときだけ有効になります。

## 仕組み

```
 slidectl.py（コントローラ） --ws--> slide_relay.py（中継） <--ws-- ブラウザのスライドページ（?ws= 付き）
```

- **ページ側（`agent-leader/index.html`）**: URL に `?ws=<中継の URL>` があるときだけ WebSocket を開きます。
  省略時は従来どおりで、DOM 要素も通信も増えません。`&key=<ROOM_KEY>` を付けると中継の URL に `?key=` として渡します。
  受け付けるコマンドは `{"cmd":"next"}` `{"cmd":"prev"}` `{"cmd":"goto","n":3}` `{"cmd":"state"}`（n は 1 始まり）。
  スライドが変わるたび（WebSocket、キー、クリック、ホイール、スワイプ、ハッシュのどれでも）に
  `{"type":"state","slide":k,"total":N,"title":"..."}` を送ります。接続中は右上に小さな点が出ます（緑: 接続中、灰: 再接続待ち）。
  中継が落ちていれば 1 秒から 10 秒の間隔で自動再接続します。
- **中継（`tools/slide_relay.py`）**: `/page`（または `?role=page`）と `/ctl`（または `?role=ctl`）の 2 役を受け付けます。
  コントローラのコマンドを全ページに転送し、ページの状態を全コントローラに転送します。
  最後の状態を覚えていて、コントローラの `{"cmd":"state"}` にはそれで答えます。ページが 1 つもなければ
  `{"type":"error","error":"no page connected"}` を返します。
- **コントローラ（`tools/slidectl.py`）**: コマンドを送り、ページの状態が返るのを待って、スライド番号、総数、題名、
  そのスライドのナレーション（`agent-leader/narration.json`）を表示します。
- **ナレーション（`agent-leader/narration.json`）**: `{"slides":[{"n":1,"title":"...","narration":"..."}, ...]}`。
  各スライドの内容を 2 から 4 文の話し言葉で書いた、読み上げ用の文章です。

## ローカルで動かす

準備（初回のみ。`tools/.venv` は git 管理外です）:

```sh
uv venv tools/.venv && uv pip install --python tools/.venv/bin/python websockets
# または: python3 -m pip install --user websockets
```

1. 中継を起動する（鍵は環境変数で渡す。ファイルに書かない）:

   ```sh
   export SLIDE_RELAY_KEY='<ROOM_KEY>'
   tools/.venv/bin/python tools/slide_relay.py --port 8765        # 127.0.0.1:8765 で待ち受け
   ```

2. 静的サーバでリポジトリを配信する:

   ```sh
   python3 -m http.server 8000 --bind 127.0.0.1
   ```

3. ブラウザでページを開く（`ws` と `key` を付ける）:

   ```
   http://127.0.0.1:8000/agent-leader/?ws=ws://127.0.0.1:8765/page&key=<ROOM_KEY>
   ```

4. 別の端末から操作する:

   ```sh
   export SLIDE_RELAY_KEY='<ROOM_KEY>'            # --key でも可
   export SLIDE_RELAY_URL='ws://127.0.0.1:8765/ctl'  # 省略時はこの値
   tools/.venv/bin/python tools/slidectl.py next
   tools/.venv/bin/python tools/slidectl.py prev
   tools/.venv/bin/python tools/slidectl.py goto 3
   tools/.venv/bin/python tools/slidectl.py state
   tools/.venv/bin/python tools/slidectl.py narrate        # いまのスライドの説明
   tools/.venv/bin/python tools/slidectl.py narrate 5      # 5 枚目へ移動して説明
   tools/.venv/bin/python tools/slidectl.py narrate --auto --delay 8   # 1 枚目から順に、8 秒おき
   tools/.venv/bin/python tools/slidectl.py narrate --auto --wait-enter # Enter で次へ
   tools/.venv/bin/python tools/slidectl.py --json next    # 1 行 JSON で出力
   ```

   出力例:

   ```
   [3 / 11] エージェントリーダーとは
   エージェントリーダーとは、複数のAIエージェントを束ねるリーダー役のエージェントです。……
   ```

   中継に届かない、鍵が違う、ページが 1 つもつながっていない、のいずれかのときは
   メッセージを出して 0 以外で終了します。

## テスト

```sh
uv pip install --python tools/.venv/bin/python pytest pytest-asyncio playwright
tools/.venv/bin/python -m pytest tools/tests
```

ブラウザのテストは `/usr/bin/google-chrome` を使います。

## 配置について

中継をどこで動かすか（手元の PC か、別の常設マシンか）は未定です。
いまはローカルでの動作確認までで、公開ページは `?ws=` を付けない限り何も変わりません。

## セキュリティ上の注意

- 中継は既定で `127.0.0.1` にしか bind しません。他のアドレスで待ち受けるには鍵（`SLIDE_RELAY_KEY`）が必須で、
  鍵なしでは起動を拒否します。
- 鍵は環境変数か起動時の引数で渡します。鍵の照合は `hmac.compare_digest` で行います。
- 公開ページ（GitHub Pages）にはホスト名、IP アドレス、ポート、鍵を**絶対に書かない**でください。
  中継の場所と鍵は、ブラウザで開くときの URL（`?ws=...&key=...`）で渡します。
- 外部に出すときは TLS（`wss://`）の終端を前段に置く前提です。中継自体は平文の `ws://` のみです。
