# AVB OBS Overlay Simulator

Version 1.0.0 / AivisVoiceBridge v1.11.1 対応（2026-12-25）

AivisVoiceBridgeのOBSブラウザーソースにおけるコメント・楽曲情報・配信イベントの表示設定を、実際の配信環境を準備せずダミーデータで試すための補助ツールです。

## 利用方法

1. [index.html](index.html) をダウンロードします。
2. HTMLファイルをChrome、Chromium、Firefoxなどのモダンなブラウザーで開きます。
3. デモプリセットで通常幅300px・強調幅350pxの差を確認できます。
4. 左側の設定を調整し、右側の動作テストで読み上げ開始・終了、曲切替、各種通知を試します。

HTML内にCSS・JavaScript・架空の画像を生成する処理を内包しています。インストール、サーバー、AVB本体、OBS、Twitch認証、インターネット接続は不要です。設定はブラウザー内でのみ処理され、ページを再読込するとデモプリセットに戻ります。

## PNG画像保存

- **現在の表示 PNG**: 現在描画されているOBSカードを、指定したブラウザーソースの実寸で書き出します。背景の透過確認用チェッカーなどは含めません。
- **通常・強調比較 PNG**: 読み上げ対象として選択した同じコメントを通常状態・読み上げ中状態で並べます。指定したプレビュー背景、実表示幅、強調による幅の差を含みます。ソース幅が不足する場合、実際に収まる幅で比較します。

PNGはCanvasを利用した再描画です。カード構造、色、実寸、テキストの折り返しを基に生成しますが、フォントの描画や影の細部はブラウザーのDOM表示とわずかに異なることがあります。

## 実際のAVBへの反映

「設定値をコピー」で、AVBが使用する以下の設定ブロックの該当項目だけをJSONとしてコピーできます。

- `obs_overlay`
- `music.obs_enabled`、`music.artwork_enabled`
- `alerts.display`

AVBの設定ファイル全体ではありません。既存の `settings/config.json` を置き換えず、AVBのWeb UIまたは既存の該当項目に反映してください。認証情報、音声設定、プレイヤー名、投稿設定、実イベントの受信有効化、シミュレーター内だけで使用する背景やソースのサイズ、ダミーデータは含めません。

実際のイベント受信、読み上げ音声合成、アルバムアートの取得・失敗処理、Twitch投稿はシミュレーションしません。実配信での表示や音声同期は、AVBとOBSを使用して確認してください。

## 保守

通常の利用にはNode.js等も不要です。ソースを編集する場合のみ、Node.js 22以降を使用してください（追加パッケージのインストール不要）。

```bash
cd tools/obs-simulator
node build.mjs
node build.mjs --check
node --test tests/model.test.mjs
```

`src/` が編集用の原本で、`index.html` が生成物です。生成物を直接変更せず、原本を修正して再生成してください。GitHub Pagesも配布物も同じ `index.html` を使用します。

次のAVBリリースでOBS表示仕様に変更がある場合は、設定例、公式ドキュメント、描画テンプレートと照合して原本・テスト・対応バージョン表記を更新してください。

## 参照した仕様

- [AVB公式リポジトリ](https://github.com/tobiishundei/AivisVoiceBridge)
- [OBS Studioとの連携](../../docs/obs-setup.md)
- [設定例](../../settings/config.json.example)
- [OBSカード描画処理](../../webui/templates/_obs_card_script.html)
- [OBSカードCSS](../../webui/templates/_obs_card_style.html)
- [OBSブラウザーソース](../../webui/templates/obs_comments.html)

MIT License（本体と同じライセンス）。HTML単体にもライセンスを収録しています。
