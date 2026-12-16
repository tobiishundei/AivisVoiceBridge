# OBS Studioとの連携

[READMEに戻る](../README.md)

このドキュメントでは、AivisVoiceBridgeの読み上げ音声を
OBS Studioで個別にキャプチャする方法について説明します。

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

### 音声出力ウィンドウ

常駐音声出力を使用している場合は、
以下の名前のウィンドウが表示されます。

`AivisVoiceBridge Audio Output`

このウィンドウでは、
音声出力の状態や簡易レベルメーターを確認できます。

読み上げ音声の出力状態を確認するために利用できます。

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

開発環境では、以下の名前が表示されることを確認しています。

- `PipeWire ALSA [python3.14]`
- `python3.14`

どちらを選択した場合でも、
読み上げ音声に対してOBS Studioの
音声ミキサーのレベルメーターが反応することを確認しています。

表示名は環境によって異なる場合があります。

両方を同時に登録すると音声が重複する可能性があるため、
正常にキャプチャできる対象を一つだけ選択してください。

現在のバージョンでは、
キャプチャ対象の名前がAivisVoiceBridgeではなく、
Pythonや音声出力基盤に由来する名前で表示される場合があります。

## 6. 音声の動作確認

Twitchチャットにテストコメントを投稿するなどして、
読み上げ音声を再生してください。

以下の項目を確認します。

- AivisVoiceBridgeから音声が再生される。
- 音声出力ウィンドウのレベルメーターが反応する。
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
- 音声出力ウィンドウが表示されている。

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

## 9. 今後の改善予定

現在、OBS Studioのキャプチャ対象には、
Pythonや音声出力基盤に由来する名前が表示される場合があります。

将来的には、AivisVoiceBridgeの音声出力を
より識別しやすい名前で表示できるよう、
改善を検討しています。

現時点では、対応時期や実装方法は未定です。

## 10. 関連リンク

- [OBS Studio公式サイト](https://obsproject.com/)
- [OBS Studio（Flathub）](https://flathub.org/apps/com.obsproject.Studio)
- [PipeWire Audio Capture](https://github.com/dimtpap/obs-pipewire-audio-capture)
- [PipeWire](https://pipewire.org/)
- [設定ガイド](configuration.md)
- [トラブルシューティング](troubleshooting.md)

---

[READMEに戻る](../README.md)
