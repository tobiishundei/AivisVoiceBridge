# AivisVoiceBridge

AivisVoiceBridge は、Twitchのチャットコメントを
AivisSpeech Engine または VOICEVOX Engine で読み上げる、
Linux向けのアプリです。

音声エンジンや話者を自由に組み合わせることができ、
ブラウザから各種設定を管理できます。

OBS Studioと連携することで、読み上げ音声を
デスクトップ音声とは独立した音声ソースとして扱えます。

## 現在のバージョン

**v1.5.0**

## 主な機能

- Twitchチャットコメントの読み上げ
- AivisSpeech Engine / VOICEVOX Engine対応
- 複数の音声エンジンの同時利用
- ユーザー種別ごとの音声プロファイル
- 話者、スタイル、話速、音高、音量の調整
- 辞書による読み替えとコメントの整形
- 連投、長文、URLのみのコメントなどの読み上げ制御
- Web UIからのTwitch認証・読み上げ開始・停止
- Client IDやClient Secretの入力が不要なTwitch認証
- 常駐音声出力と簡易レベルメーター
- OBS Studioでの読み上げ音声の個別キャプチャ
- 旧認証方式の互換起動（楽曲情報の自動投稿は旧方式のみの実験的機能）

## 対応環境

v1.4.0以降はLinuxを正式なサポート対象とします。

| OS | サポート方針 |
| --- | --- |
| Ubuntu | 主な開発・動作確認環境 |
| Fedora | 動作確認対象 |
| その他のLinux | 未検証 |
| Windows | サポート対象外 |

### 動作確認済み環境

- Ubuntu 26.04（v1.5.0の新認証・読み上げを確認）
- Fedora Linux 45（v1.4.0の動作確認実績。v1.5.0の新認証は未検証）

Windows向けの既存コードは残していますが、
v1.4.0以降はWindowsでの動作確認や互換性の維持を保証しません。

従来のWindows向け導入手順は
[v1.3.0のREADME](https://github.com/tobiishundei/AivisVoiceBridge/blob/v1.3.0/README.md)
を参照してください。

## 必要環境

- Linuxデスクトップ環境（PipeWire推奨）
- Git
- uv（未導入の場合はインストーラーから導入可能）
- PortAudio
- AivisSpeech Engine または VOICEVOX Engine
- Twitchアカウント（配信する本人のアカウント）

Python 3.14と必要なPythonパッケージは、
インストーラーを使用して導入できます。

Docker、NVIDIA GPU、OBS Studioは必須ではありません。

## クイックスタート

### 1. インストール

```bash
umask 022
git clone https://github.com/tobiishundei/AivisVoiceBridge.git
cd AivisVoiceBridge
./install.sh
```

インストーラーはPythonの実行環境と依存パッケージを準備し、
初回導入時には設定ファイルを作成します。

既存の設定ファイルは上書きしません。

### 2. 音声エンジンの準備

既に音声エンジンを利用している場合は、
そのエンジンを引き続き使用できます。

Docker Composeを使用する場合は、
次のコマンドで両方の音声エンジンを起動できます。

#### CPU版

```bash
docker compose up -d
```

#### NVIDIA GPU版

```bash
docker compose -f compose.yaml -f compose.gpu.yaml up -d
```

Docker Composeを利用するには、Dockerの事前導入が必要です。
NVIDIA GPU版には対応するドライバーと
NVIDIA Container Toolkitも必要です。

詳しくは[音声エンジンの導入と管理](docs/tts-engines.md)を参照してください。

### 3. Web UIを起動

プロジェクトのディレクトリから以下を実行します。

```bash
uv run --locked -m webui.app
```

ブラウザで [http://127.0.0.1:17564](http://127.0.0.1:17564) を開きます。
音声エンジンへの接続先や話者などを設定できます。

### 4. Twitchで認証する

1. 「Twitch認証・読み上げ」欄で「Twitchで認証」を押す。
2. 一時表示されたコードを「Twitch認証ページを開く」から開いたページに入力する。
3. 読み上げたい自分のチャンネルのアカウントで認証を許可する。
4. Web UIに戻り、認証アカウントと読み上げ対象を確認する。

Twitch Developer Consoleへの利用者自身のアプリ登録、Client ID、Client Secret、Redirect URIの設定は不要です。新方式で要求するのはチャット読み取り権限のみです。

### 5. 読み上げ開始

Web UIで「読み上げ開始」を押します。
「コメント受信中」と表示されたら、コメントを投稿して音声を確認してください。

中断するときは「停止」を押します。Web UIを終了する場合は、起動したターミナルで `Ctrl+C` を押してください。

次回は保存済みの認証情報を利用できます。
詳しくは[Twitchの初期設定と認証](docs/twitch-setup.md)を参照してください。

#### 音声テスト

読み上げを停止した状態で以下を実行すると、Twitchへ接続せず音声出力を確認できます。

```bash
uv run --locked main.py --audio-test
```

#### v1.4.0以前からの更新

設定・辞書・旧認証情報をバックアップしてから更新してください。
旧方式のトークンを新方式へ自動転用せず、初回に新方式の認証を行います。
旧方式を継続利用する場合は[移行手順と互換起動](docs/installation.md)を参照してください。

## OBS Studioとの連携

Linuxでは、Flathub版のOBS Studioと
PipeWire Audio Captureプラグインの組み合わせを推奨します。

標準の `persistent` 音声出力では、
常駐音声出力ウィンドウと簡易レベルメーターが表示されます。

音声ストリームが常時保持されるため、
読み上げ音声を再生していない間もOBSから選択できます。

詳しくは[OBS Studioとの連携](docs/obs-setup.md)を参照してください。

## アンインストール

```bash
./uninstall.sh
```

アンインストーラーは本アプリのPython仮想環境を削除します。

設定ファイル、Twitchトークン、辞書、
音声エンジンのデータなどは保持されます。

## ドキュメント

| ドキュメント | 内容 |
| --- | --- |
| [インストールと更新](docs/installation.md) | 必要環境、導入、更新、アンインストール |
| [音声エンジンの導入と管理](docs/tts-engines.md) | Docker、CPU・GPU、データ管理 |
| [OBS Studioとの連携](docs/obs-setup.md) | OBSの導入と個別音声キャプチャ |
| [Twitchの初期設定と認証](docs/twitch-setup.md) | 初回認証、読み上げ、再認証、認証解除 |
| [設定ガイド](docs/configuration.md) | Web UI、音声プロファイル、辞書など |
| [トラブルシューティング](docs/troubleshooting.md) | 問題発生時の確認と対処 |
| [セキュリティ](docs/security.md) | 認証情報の管理と利用上の注意 |
| [変更履歴](CHANGELOG.md) | バージョンごとの変更内容 |

## セキュリティ

Twitchの認証情報や個人設定を第三者に公開しないでください。

Web UIはローカル専用の操作画面です。
インターネットへ公開しないでください。

## ライセンス

AivisVoiceBridge本体はMIT Licenseで公開しています。

AivisSpeech Engine、VOICEVOX Engine、各音声モデル、
音声ライブラリ、OBS Studio、PipeWire Audio Captureなどの
外部ソフトウェアは、それぞれのライセンスや利用規約に従ってください。

音声エンジン本体・音声モデルは各配布元から取得します。
公開リポジトリには、個人のトークンや秘密情報を含めないでください。

付属の個人用辞書ファイル
`dictionaries/personal/personal.json` はGitの追跡対象です。

個人用辞書を編集する場合は、個人情報や機密情報を
誤ってコミット・公開しないよう注意してください。

また、AivisVoiceBridgeを更新する前に、
編集した辞書ファイルのバックアップを取得してください。

## 謝辞

AivisSpeech、VOICEVOX、OBS Studio、PipeWire Audio Captureをはじめ、
本アプリが利用するオープンソースソフトウェアの開発者の方々に感謝します。
