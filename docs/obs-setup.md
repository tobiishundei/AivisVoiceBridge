# OBS Studioとの連携

[READMEに戻る](../README.md)

このドキュメントでは、AivisVoiceBridgeの読み上げ音声を
OBS Studioで個別にキャプチャする方法と、配信画面にコメントを表示する方法を説明します。

OBS StudioはAivisVoiceBridgeの必須ソフトウェアではありません。
配信や録画を行わない場合は、この設定は不要です。

## 1. 推奨環境

LinuxでのOBS連携には、以下の構成を推奨します。

- PipeWire
- OBS Studio（Flathub版）
- PipeWire Audio Capture
- AivisVoiceBridgeの常駐音声出力

開発環境では、Flathub版のOBS Studioを使用して
安定した動作を確認しています。

### 動作確認済み環境

| 項目 | 内容 |
| --- | --- |
| OS | Ubuntu 26.04 |
| 音声基盤 | PipeWire |
| OBS Studio | 33.0.3（Flathub版） |
| PipeWire Audio Capture | 1.2.2（Flathub版） |

その他の配布形式のOBS Studioでも動作する可能性があります。

## 2. OBS Studioの導入

FlatpakとFlathubが利用できる環境で、
以下のコマンドを実行してください。

```bash
flatpak install flathub com.obsproject.Studio
```

既にFlathub版のOBS Studioを使用している場合は、
再インストールする必要はありません。

FlatpakやFlathubの導入方法については、
以下の公式サイトを参照してください。

https://flathub.org/setup

OBS Studio:

https://flathub.org/apps/com.obsproject.Studio

## 3. PipeWire Audio Captureの導入

以下のコマンドでプラグインを導入します。

```bash
flatpak install flathub com.obsproject.Studio.Plugin.PipeWireAudioCapture
```

OBS Studioを起動している場合は、
プラグインの導入後にOBS Studioを再起動してください。

PipeWire Audio Captureの詳細については、
以下のページを参照してください。

https://github.com/dimtpap/obs-pipewire-audio-capture

## 4. AivisVoiceBridgeの音声出力

AivisVoiceBridgeでは、
標準の音声出力方式として常駐音声出力を使用します。

読み上げが行われていない間も、
音声出力ストリームを維持します。

これにより、OBS Studioでキャプチャ対象を選択する際に、
読み上げ音声を再生し続ける必要がありません。

### 音声出力の状態

音声プレイヤーはバックグラウンドで動作し、独立ウィンドウを表示しません。
Web UIから読み上げを開始した場合は、読み上げ操作欄で出力レベルの目安を確認できます。

## 5. OBS Studioでの設定

### AivisVoiceBridgeの起動

音声エンジンを起動し、Twitch認証を済ませてWeb UIの「読み上げ開始」を押してください。[Twitch認証の手順](twitch-setup.md)

端末から直接起動する場合は、Web UIからの読み上げを停止してから以下を実行してください。

```bash
uv run --locked main.py
```

常駐音声出力が正常に動作していることを確認してください。

### 音声キャプチャソースの追加

1. OBS Studioを起動します。
2. 使用するシーンを選択します。
3. ソースの追加メニューを開きます。
4. PipeWire Audio Captureのアプリケーション音声キャプチャを選択します。
5. AivisVoiceBridgeの音声出力に対応する対象を選択します。

ソースの名称は、
OBS Studioの言語設定やプラグインのバージョンによって
異なる場合があります。

### キャプチャ対象の選択

標準設定の常駐音声出力は、PipeWireへ `AivisVoiceBridge` という
アプリケーション名とストリーム名を通知します。
OBSのキャプチャ対象から同名のアプリケーションを選択してください。

OBSプラグインでアプリケーション名を優先する照合方式を選択できる場合は、
他のPythonアプリケーションとの区別のため、その方式を推奨します。
表示名はOSの音声基盤やプラグインによって異なる場合があります。
実行ファイル名はPythonのままです。

同じ音声を複数の対象で同時にキャプチャしないでください。

## 6. 音声の動作確認

Twitchチャットにテストコメントを投稿するなどして、
読み上げ音声を再生してください。

以下の項目を確認します。

- AivisVoiceBridgeから音声が再生される。
- Web UIから開始した場合、Web UIの出力レベル表示が反応する。
- OBS Studioの音声ミキサーが反応する。
- デスクトップ音声とは独立して音量を調整できる。
- 読み上げ音声が重複していない。

必要に応じてOBS Studioで短時間のテスト録画を行い、
実際に録画された音声も確認してください。

### AivisVoiceBridge単体の音声テスト

AivisVoiceBridge本体を終了した状態で、
以下のコマンドを実行できます。

```bash
uv run --locked main.py --audio-test
```

通常ユーザーの音声プロファイルを使用して、
テスト音声を再生します。

この音声テストには、
Twitchへの接続やOBS Studioの起動は必要ありません。

音声テストはAivisVoiceBridge単体の
音声合成と音声出力を確認するための機能です。

OBS Studioのキャプチャ対象を設定するために、
長時間のテスト音声を再生する必要はありません。

## 7. 音声の重複に関する注意

OBS Studioでデスクトップ音声と
アプリケーション音声を同時にキャプチャしている場合、
AivisVoiceBridgeの音声が重複する可能性があります。

AivisVoiceBridgeの音声を個別に管理する場合は、
OBS Studioの音声キャプチャ構成を確認してください。

ゲーム音声、音楽、マイク、
AivisVoiceBridgeの読み上げ音声などを
必要に応じて個別に管理することを推奨します。

OBS Studioの音声モニタリング設定によっても、
音声が重複する場合があります。

配信や録画を開始する前に確認してください。

## 8. 問題が発生した場合

### キャプチャ対象が表示されない

以下の項目を確認してください。

- PipeWireが正常に動作している。
- PipeWire Audio Captureが導入されている。
- プラグインの導入後にOBS Studioを再起動している。
- AivisVoiceBridge本体が起動している。
- 常駐音声出力を使用している。
- 常駐音声出力の状態をWeb UIやターミナルの起動ログで確認する。

### OBS Studioのレベルメーターが反応しない

以下の項目を確認してください。

- AivisVoiceBridgeから正常に音声が再生されている。
- 正しいキャプチャ対象を選択している。
- OBS Studioで対象の音声がミュートされていない。
- 音声ミキサーの音量設定が適切である。

AivisVoiceBridge自体から音声が再生されない場合は、
先に音声エンジンや音声プロファイルの設定を確認してください。

### AivisVoiceBridgeの再起動後に音声を取得できない

OBS Studioでキャプチャ対象が
正しく選択されているか確認してください。

必要に応じてキャプチャ対象を再選択してください。

### 音声が二重に聞こえる

以下の項目を確認してください。

- 同じ音声を複数のソースでキャプチャしていないか。
- デスクトップ音声にも読み上げ音声が含まれていないか。
- 音声モニタリングによって重複していないか。

## 9. 表示名に関する補足

OSの音声基盤やOBSプラグインの違いにより、設定したアプリケーション名ではなくPython等の名前になる場合があります。
表示名の変更は実行ファイルの改名ではありません。

## 10. OBSブラウザソースでコメントを表示する（v1.8.0以降）

### ブラウザソースの追加

1. OBSと同じPCでAivisVoiceBridgeのWeb UIを起動します。
2. 「OBSコメント表示」メニューで「URLをコピー」を押します。
3. OBSの対象シーンに「ブラウザ」ソースを追加します。名前は任意です（例：AivisVoiceBridge コメント）。
4. URLに `http://127.0.0.1:17564/obs/comments` を指定します。
5. 幅480、高さ720を目安に設定します。配信レイアウトに合わせて変更可能です。
6. Web UIから「読み上げ開始」を押し、実際のTwitchコメントで表示を確認します。

コメントがない間は透明です。ブラウザソースから音声は出力されないため、読み上げ音声は従来の音声キャプチャから取得します。

### 表示デザインの調整

Web UIの「OBSコメント表示」で調整します。サンプルプレビューは配信画面に送信されません。

| 項目 | 初期値 | 設定範囲 |
| --- | --- | --- |
| 最大表示件数 | 6件 | 1～12件 |
| 表示時間 | 120秒 | 0～600秒（0は時間制限なし） |
| 文字サイズ | 21px | 16～40px |
| カードの不透明度 | 90% | 0～100% |
| テーマ | ダーク | ダーク／ライト |
| 読み上げ中の強調色 | ミント | ミント／ブルー／アンバー／ピンク |

「設定を保存・反映」を押すと、再起動せずにOBSへ反映されます。
表示件数は上限です。画面に収まる範囲で再生中のコメントを優先します。
表示時間の制限がない場合でも、古いコメントは新しいコメントによって入れ替わります。
「コメント表示を消去」はOBSの表示だけを消去し、Twitchのメッセージや読み上げ待ちは変更しません。

### 読み上げとの同期

常駐音声出力では、実際の再生開始と終了に合わせてコメントが強調・解除されます。
OBSの描画や音声経路に遅延があるため、フレーム単位の同期は保証しません。
他の音声出力方式では表示のみです。CLIで別プロセスとして開始した読み上げとは連動しません。

読み上げを停止するとコメント表示は消去されます。
楽曲自動投稿の表示、モデレーターによる削除の即時反映には未対応です。
配信前にテストし、配信画面へ表示する情報を確認してください。

## 11. 関連リンク

- [OBS Studio公式サイト](https://obsproject.com/)
- [OBS Studio（Flathub）](https://flathub.org/apps/com.obsproject.Studio)
- [PipeWire Audio Capture](https://github.com/dimtpap/obs-pipewire-audio-capture)
- [PipeWire](https://pipewire.org/)
- [設定ガイド](configuration.md)
- [トラブルシューティング](troubleshooting.md)

---

[READMEに戻る](../README.md)
