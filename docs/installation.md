# インストールと更新

[READMEに戻る](../README.md)

このドキュメントでは、AivisVoiceBridgeのインストール、
既存環境からの移行、更新、アンインストールについて説明します。

## 1. 対応環境

v1.4.0以降はLinuxを正式なサポート対象とします。

### 動作確認済みOS

- Ubuntu 26.04
- Fedora Linux 45

その他のLinuxディストリビューションについては、
動作する可能性がありますが、現時点では未検証です。

Windowsでのインストーラーの利用には対応していません。

### 必要なソフトウェア

- Linuxデスクトップ環境
- Bash
- Git
- curl（uvを自動導入する場合）
- uv
- PortAudio
- Python 3.14
- Tkinter
- AivisSpeech Engine または VOICEVOX Engine

uv、Python 3.14、Pythonの依存パッケージは、
インストーラーを使用して準備できます。

音声基盤にはPipeWireを推奨します。

### オプションのソフトウェア

| ソフトウェア | 用途 |
| --- | --- |
| Docker / Docker Compose | 音声エンジンの導入と管理 |
| NVIDIAドライバー | NVIDIA GPUによる音声合成 |
| NVIDIA Container Toolkit | DockerコンテナでのNVIDIA GPU利用 |
| OBS Studio | 配信時の音声キャプチャ |
| PipeWire Audio Capture | OBSでの個別音声キャプチャ |
| playerctl | 音楽情報の自動投稿 |

これらはAivisVoiceBridge本体のインストールには必須ではありません。

## 2. ハードウェアの目安

AivisVoiceBridge本体に加えて、
利用する音声エンジンの動作に必要なリソースを確保してください。

### CPUによる音声合成

以下の環境で、両方の音声エンジンを使用した動作確認を行っています。

- Fedora Linux 45
- AMD Ryzen 5 2600
- メモリ16GB
- AivisSpeech Engine CPU版
- VOICEVOX Engine CPU版

両方の音声エンジンをCPUで動作させる場合は、
メモリ16GB以上を目安としてください。

### NVIDIA GPUによる音声合成

以下の環境で動作確認を行っています。

- Ubuntu 26.04
- NVIDIA GeForce RTX 4060
- AivisSpeech Engine NVIDIA GPU版
- VOICEVOX Engine NVIDIA GPU版

NVIDIA GPUは必須ではありません。
GPUを利用できない環境でもCPU版の音声エンジンを使用できます。

AMD GPUやIntel GPUによる音声合成は、
現時点では本プロジェクトの動作確認対象外です。

### ストレージ

Docker Composeで両方の音声エンジンを新規導入する場合は、
20GB以上の空き容量を目安としてください。

追加の音声モデルやバックアップを保存する場合は、
さらに空き容量が必要になります。

既存の音声エンジンを利用する場合は、
新たにDockerイメージを取得する必要はありません。

ここで示すハードウェア構成や容量は、
実機での動作確認に基づく目安です。
厳密な最低動作要件ではありません。

ゲームやOBS Studioなどを同時に使用する場合は、
それらの動作に必要なリソースも考慮してください。

## 3. 事前準備

### Ubuntu

Git、curl、PortAudioが未導入の場合は、
以下のコマンドで導入できます。

```bash
sudo apt update
sudo apt install git curl libportaudio2
```

### Fedora

Git、curl、PortAudioが未導入の場合は、
以下のコマンドで導入できます。

```bash
sudo dnf install git curl portaudio
```

既に導入されているパッケージを削除する必要はありません。

### 音楽情報の自動投稿を利用する場合

音楽情報の自動投稿は実験的機能です。

利用する場合は、playerctlを導入してください。

Ubuntu:

```bash
sudo apt install playerctl
```

Fedora:

```bash
sudo dnf install playerctl
```

この機能を利用しない場合は導入不要です。

## 4. 初回インストール

### リポジトリの取得

任意の作業ディレクトリで以下を実行します。

```bash
git clone https://github.com/tobiishundei/AivisVoiceBridge.git
cd AivisVoiceBridge
```

### インストーラーの実行

```bash
./install.sh
```

インストーラーは一般ユーザーで実行してください。

`sudo ./install.sh` のように、
管理者権限で実行する必要はありません。

### インストーラーの処理内容

インストーラーは以下の処理を順番に実行します。

1. uvの確認と必要に応じた導入
2. Python 3.14の準備
3. Pythonの依存パッケージの導入
4. 実行時依存関係の確認
5. オプションのソフトウェアの確認
6. 設定ファイルの準備

uvが導入されていない場合は、
公式インストーラーを使用するか確認されます。

```text
Install uv? [y/N]:
```

導入する場合は `y` を入力してください。

uvの公式サイト:

https://docs.astral.sh/uv/

Pythonはuvによって管理されます。
通常のシステムPythonを置き換える必要はありません。

Pythonの依存パッケージは `uv.lock` に基づいて導入されます。

既存の `settings/config.json` は上書きしません。

インストーラーはDockerやNVIDIAドライバーを自動導入せず、
音声エンジンのコンテナも自動起動しません。

### uvが見つからない場合

新しいターミナルでuvが見つからない場合は、
以下を実行してください。

```bash
export PATH="$HOME/.local/bin:$PATH"
```

この設定は現在のシェルに対して有効です。

必要に応じて、使用しているシェルの設定ファイルに
PATHの設定を追加してください。

### インストール完了後

音声エンジンの準備とTwitchの設定を行ってください。

- [音声エンジンの導入と管理](tts-engines.md)
- [Twitchの初期設定と認証](twitch-setup.md)

## 5. v1.3.0からの移行

v1.3.0以前の環境では、
Pythonの仮想環境を手動で作成していた場合があります。

v1.4.0ではuvを使用したPython環境の管理に変更しています。

既存の設定や音声エンジンのデータを保持したまま
移行することを推奨します。

### 移行前の準備

AivisVoiceBridge本体とWeb UIを終了してください。

既存の設定、トークン、辞書などをバックアップしてください。

主なバックアップ対象は以下のとおりです。

| 対象 | 内容 |
| --- | --- |
| `settings/config.json` | アプリの設定 |
| `settings/config.json.backup` | 設定のバックアップ |
| `tokens/` | Twitch認証情報 |
| `dictionaries/` | 辞書データ |
| 既存の音声エンジンのデータ | 音声モデル、ユーザー辞書など |

存在しないファイルやディレクトリは、
バックアップする必要はありません。

トークンの保存先を変更している場合は、
変更後の保存先もバックアップしてください。

バックアップには認証情報が含まれるため、
第三者がアクセスできない場所に保存してください。

詳しくは[セキュリティ](security.md)を参照してください。

### Gitの状態確認

```bash
git status
```

ソースコードを独自に変更している場合は、
更新前に変更内容を確認してください。

未コミットの変更を強制的に削除する必要はありません。

### 既存のPython仮想環境の退避

既存の仮想環境が `.venv` にある場合は、
削除せずに一時的に退避することを推奨します。

以下は、既存の `.venv` が実際に存在し、
退避先が存在しない場合の例です。

```bash
mv -- .venv ../AivisVoiceBridge-venv-backup
```

既存の仮想環境がない場合は、この操作は不要です。

退避した仮想環境は移行時の保険として保持してください。
移動先でそのまま実行できるとは限りません。

### ソースコードの更新

mainブランチを使用している場合は、
以下のコマンドで更新できます。

```bash
git pull --ff-only
```

更新時にエラーが発生した場合は、
強制的に変更を上書きせず、原因を確認してください。

### インストーラーの実行

```bash
./install.sh
```

uvによって新しいPython実行環境と
依存パッケージが準備されます。

既存の設定ファイルは上書きされません。

### 移行後の確認

以下の項目を確認してください。

- Web UIが正常に起動する
- 既存の設定が保持されている
- 音声エンジンに接続できる
- 話者や音声プロファイルが保持されている
- 音声テストが正常に動作する
- Twitchに正常に接続できる
- 既存の辞書が利用できる

移行後の動作に問題がないことを確認してから、
退避した仮想環境の削除を検討してください。

### 既存のDocker環境について

既存のAivisSpeech EngineやVOICEVOX Engineは、
引き続き使用できます。

v1.4.0で追加されたDocker Compose構成への移行は任意です。

既存のコンテナや音声モデルを削除する必要はありません。

新しいDocker Compose構成を使用する場合は、
ポートの競合やデータの移行方法に注意してください。

詳しくは[音声エンジンの導入と管理](tts-engines.md)を参照してください。

## 6. 動作確認と起動

以下のコマンドは、
AivisVoiceBridgeのプロジェクトディレクトリで実行してください。

### Web UI

```bash
uv run --locked -m webui.app
```

ブラウザで以下のURLを開いてください。

http://127.0.0.1:17564

音声エンジンへの接続先、話者、
音声プロファイルなどを設定できます。

詳しくは[設定ガイド](configuration.md)を参照してください。

### 音声テスト

音声エンジンを起動した状態で実行してください。

```bash
uv run --locked main.py --audio-test
```

通常ユーザーの音声プロファイルを使用して、
テスト音声を再生します。

Twitchへの接続やOBS Studioの起動は不要です。

### AivisVoiceBridge本体

```bash
uv run --locked main.py
```

初回起動時はTwitchの認証が必要です。

正常に接続されると、Twitchチャットの読み上げを開始します。

### 終了方法

本体やWeb UIを終了する場合は、
それぞれを起動したターミナルで `Ctrl+C` を押してください。

Dockerで起動した音声エンジンは、
AivisVoiceBridge本体とは独立して動作します。

音声エンジンの停止方法については、
[音声エンジンの導入と管理](tts-engines.md)を参照してください。

## 7. v1.4.0以降の更新

更新前にAivisVoiceBridge本体とWeb UIを終了し、
必要なデータをバックアップしてください。

更新内容は[変更履歴](../CHANGELOG.md)を参照してください。

mainブランチを使用している場合は、
以下の手順で更新できます。

```bash
git pull --ff-only
./install.sh
```

インストーラーを再実行することで、
更新後の依存パッケージを準備できます。

既存の設定ファイルは上書きされません。

新しいバージョンで設定項目が追加された場合などは、
変更履歴や移行手順を確認してください。

Dockerイメージや音声エンジンの更新は、
インストーラーによって自動実行されません。

## 8. アンインストール

AivisVoiceBridge本体とWeb UIを終了してから、
以下のコマンドを実行してください。

```bash
./uninstall.sh
```

アンインストーラーは一般ユーザーで実行してください。

削除前に確認が表示されます。

### 削除されるもの

- AivisVoiceBridgeのPython仮想環境 `.venv`

### 保持されるもの

- AivisVoiceBridgeのソースコード
- 設定ファイル
- Twitchトークン
- 辞書データ
- バックアップファイル
- uv
- uvが管理するPython
- システムのPython
- OSのパッケージ
- Dockerコンテナ
- Dockerイメージ
- 音声エンジンのデータ

アンインストーラーは音声エンジンを自動停止しません。

### 再インストール

アンインストール後は、
以下のコマンドでPython実行環境を再構築できます。

```bash
./install.sh
```

保持されている設定やトークンは引き続き利用できます。

### 完全に削除する場合

ソースコードや個人設定なども削除する場合は、
必要なデータをバックアップしたうえで、
利用者自身で削除してください。

uvやDockerは他のアプリケーションでも
利用されている可能性があります。

AivisVoiceBridgeを削除するためだけに、
これらを削除する必要はありません。

Dockerの音声エンジンやデータの削除については、
[音声エンジンの導入と管理](tts-engines.md)を参照してください。

## 9. インストール時に問題が発生した場合

インストーラーに表示されたエラーメッセージを確認してください。

必要なシステムパッケージを導入した後は、
インストーラーを再実行できます。

```bash
./install.sh
```

詳しくは以下のドキュメントを参照してください。

- [トラブルシューティング](troubleshooting.md)
- [セキュリティ](security.md)

---

[READMEに戻る](../README.md)
