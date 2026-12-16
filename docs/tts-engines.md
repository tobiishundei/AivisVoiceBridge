# 音声エンジンの導入と管理

[READMEに戻る](../README.md)

AivisVoiceBridgeは、以下の音声エンジンに対応しています。

- AivisSpeech Engine
- VOICEVOX Engine

どちらか一方だけを使用することも、
両方を同時に使用することもできます。

## 1. 音声エンジンの選択

### 既存の音声エンジンを使用する場合

既に動作している音声エンジンがある場合は、
その環境を引き続き使用できます。

Docker Composeによる新規導入は必須ではありません。

Web UIのホームおよび「音声エンジン」で、各エンジンの保存済み接続先と接続状況を確認できます。
接続するエンジンを選択し、接続先を設定してください。
未導入の場合は「音声エンジンが未導入・未起動の場合」を開き、
CPU版または準備済みのNVIDIA GPU環境を選ぶと、付属Composeの起動コマンドをコピーできます。
既存エンジンの起動・停止やDocker操作は自動では行いません。

標準の接続先は以下のとおりです。

| 音声エンジン | 接続先 |
| --- | --- |
| AivisSpeech Engine | http://127.0.0.1:10101 |
| VOICEVOX Engine | http://127.0.0.1:50021 |

### Docker Composeを使用する場合

v1.4.0から、音声エンジンを管理するための
Docker Composeファイルを同梱しています。

| ファイル | 用途 |
| --- | --- |
| `compose.yaml` | CPU版の音声エンジン |
| `compose.gpu.yaml` | NVIDIA GPU版への切り替え |

音声エンジンには公式のDockerイメージを使用しています。

AivisVoiceBridge本体はDockerコンテナ内ではなく、
uvで管理されたPython環境で動作します。

## 2. Dockerの事前準備

Docker Composeを使用する場合は、
Docker EngineとDocker Composeプラグインを導入してください。

AivisVoiceBridgeのインストーラーは、
Dockerを自動的に導入しません。

### Dockerの公式導入手順

- [Ubuntu](https://docs.docker.com/engine/install/ubuntu/)
- [Fedora](https://docs.docker.com/engine/install/fedora/)

OSに対応した公式の導入手順を参照してください。

### 動作確認

```bash
docker --version
docker compose version
docker info
```

Dockerが導入されていても、
Dockerサービスが停止している場合や、
現在のユーザーにアクセス権限がない場合は利用できません。

必要に応じてDockerの公式ドキュメントを参照してください。

- [Linux post-installation steps for Docker Engine](https://docs.docker.com/engine/install/linux-postinstall/)

Dockerグループへの所属は、
実質的に管理者権限に相当する強い権限を付与します。

信頼できるユーザーにのみ権限を付与してください。

## 3. CPU版の起動

以下のコマンドは、
AivisVoiceBridgeのプロジェクトディレクトリで実行してください。

### 両方の音声エンジンを起動

```bash
docker compose up -d
```

### AivisSpeech Engineのみ起動

```bash
docker compose up -d aivisspeech
```

### VOICEVOX Engineのみ起動

```bash
docker compose up -d voicevox
```

初回起動時にはDockerイメージの取得や、
音声モデルのダウンロードなどが行われます。

インターネット接続やPCの性能によっては、
利用可能になるまで時間がかかる場合があります。

必要なストレージ容量やメモリの目安については、
[インストールと更新](installation.md)を参照してください。

## 4. NVIDIA GPU版の起動

### 必要環境

- 対応するNVIDIA GPU
- 対応するNVIDIAドライバー
- NVIDIA Container Toolkit
- Docker Compose 2.30.0以降

NVIDIA Container Toolkitについては、
以下の公式ドキュメントを参照してください。

https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html

NVIDIA GPUとドライバーの認識状態は、
以下のコマンドで確認できます。

```bash
nvidia-smi
```

ただし、`nvidia-smi` が正常に動作するだけでは、
Dockerコンテナ内でGPUを利用できることは保証されません。

NVIDIA Container Toolkitの設定も必要です。

### 両方の音声エンジンを起動

```bash
docker compose -f compose.yaml -f compose.gpu.yaml up -d
```

### AivisSpeech Engineのみ起動

```bash
docker compose -f compose.yaml -f compose.gpu.yaml up -d aivisspeech
```

### VOICEVOX Engineのみ起動

```bash
docker compose -f compose.yaml -f compose.gpu.yaml up -d voicevox
```

GPU版では、音声エンジンのコンテナに
NVIDIA GPUへのアクセスが許可されます。

AMD GPUやIntel GPUによる音声合成は、
現在のCompose構成のサポート対象外です。

## 5. 起動状態の確認

### CPU版

```bash
docker compose ps -a
```

### NVIDIA GPU版

```bash
docker compose -f compose.yaml -f compose.gpu.yaml ps -a
```

Compose構成には以下のサービスが含まれています。

| サービス名 | 用途 |
| --- | --- |
| `aivisspeech-init` | AivisSpeechのデータ領域の初期化 |
| `voicevox-init` | VOICEVOXのデータ領域の初期化 |
| `aivisspeech` | AivisSpeech Engine本体 |
| `voicevox` | VOICEVOX Engine本体 |

初期化用サービスはデータ領域の所有者を設定し、
正常に処理が完了すると終了します。

`aivisspeech-init` と `voicevox-init` が
`Exited (0)` と表示されることは正常です。

音声エンジン本体は起動状態を維持します。

### APIによる確認

AivisSpeech Engine:

```bash
curl -fsS http://127.0.0.1:10101/version
```

VOICEVOX Engine:

```bash
curl -fsS http://127.0.0.1:50021/version
```

バージョン情報が取得できれば、
音声エンジンのAPIに接続できています。

ただし、実際の音声合成が正常に動作することは、
音声テストなどで別途確認してください。

### ログの確認

CPU版:

```bash
docker compose logs --tail=100 aivisspeech voicevox
```

NVIDIA GPU版:

```bash
docker compose -f compose.yaml -f compose.gpu.yaml \
  logs --tail=100 aivisspeech voicevox
```

ログを継続して確認する場合は `-f` を追加してください。

ログの表示は `Ctrl+C` で終了できます。
ログ表示を終了してもコンテナは停止しません。

## 6. AivisVoiceBridgeからの接続

音声エンジンを起動した後、
AivisVoiceBridgeのWeb UIを起動します。

```bash
uv run --locked -m webui.app
```

ブラウザで以下のURLを開いてください。

http://127.0.0.1:17564

音声エンジンの接続先を設定し、
接続確認を行ってください。

話者や音声プロファイルを設定した後、
音声テストを実行できます。

```bash
uv run --locked main.py --audio-test
```

音声テストにはTwitchへの接続や
OBS Studioの起動は必要ありません。

音声プロファイルの詳細については、
[設定ガイド](configuration.md)を参照してください。

## 7. 停止と再起動

AivisVoiceBridge本体を終了しても、
Dockerで起動した音声エンジンは停止しません。

### 停止

CPU版:

```bash
docker compose stop
```

NVIDIA GPU版:

```bash
docker compose -f compose.yaml -f compose.gpu.yaml stop
```

コンテナとデータは保持されます。

### 停止したコンテナの起動

CPU版:

```bash
docker compose up -d
```

NVIDIA GPU版:

```bash
docker compose -f compose.yaml -f compose.gpu.yaml up -d
```

通常の起動時と同じコマンドを使用します。

Composeの設定やサービス間の依存関係に基づいて、
必要なコンテナの起動や再作成が行われます。

名前付きボリュームに保存されたデータは保持されます。

### 再起動

CPU版:

```bash
docker compose restart aivisspeech voicevox
```

NVIDIA GPU版:

```bash
docker compose -f compose.yaml -f compose.gpu.yaml \
  restart aivisspeech voicevox
```

### コンテナの削除

CPU版:

```bash
docker compose down
```

NVIDIA GPU版:

```bash
docker compose -f compose.yaml -f compose.gpu.yaml down
```

通常の `down` では、
コンテナやCompose用ネットワークが削除されますが、
名前付きボリュームに保存されたデータは保持されます。

### OS再起動後の動作

音声エンジン本体には、
`restart: unless-stopped` を設定しています。

DockerサービスがOS起動時に自動起動する環境では、
手動で停止していない音声エンジンも自動起動します。

AivisVoiceBridge本体やWeb UIの自動起動は、
現在のインストーラーでは設定しません。

## 8. CPU版とNVIDIA GPU版の切り替え

CPU版とNVIDIA GPU版では、
同じ名前付きボリュームを使用します。

そのため、通常は音声モデルやユーザー辞書を保持したまま
切り替えることができます。

切り替え前にはAivisVoiceBridge本体を終了し、
必要なデータをバックアップしてください。

### CPU版からNVIDIA GPU版へ

```bash
docker compose down
docker compose -f compose.yaml -f compose.gpu.yaml up -d
```

### NVIDIA GPU版からCPU版へ

```bash
docker compose -f compose.yaml -f compose.gpu.yaml down
docker compose up -d
```

切り替え後はAPIへの接続と音声合成を確認してください。

CPU版とGPU版を別々のプロジェクトとして同時に起動する場合は、
ポートやデータ領域の競合に注意が必要です。

本ドキュメントでは、
同一のComposeプロジェクト内での切り替えを想定しています。

独自のComposeファイルを追加している場合は、
起動・停止・切り替え時にそのファイルも指定してください。

## 9. 音声エンジンのデータ管理

### 名前付きボリューム

音声エンジンのデータは、
Dockerの名前付きボリュームに保存されます。

標準のComposeプロジェクト名は `aivisvoicebridge` です。

| 音声エンジン | ボリューム名 |
| --- | --- |
| AivisSpeech | `aivisvoicebridge_aivisspeech-data` |
| VOICEVOX | `aivisvoicebridge_voicevox-data` |

Composeプロジェクト名を変更した場合は、
実際のボリューム名も変わります。

ボリュームの一覧は以下のコマンドで確認できます。

```bash
docker volume ls
```

### コンテナ内の保存先

| 音声エンジン | 保存先 |
| --- | --- |
| AivisSpeech | `/home/user/.local/share/AivisSpeech-Engine-Dev` |
| VOICEVOX | `/home/user/.local/share/voicevox-engine` |

これらの領域には、
音声モデルやユーザー辞書など、
各音声エンジンが管理するデータが保存されます。

AivisVoiceBridge本体の設定や辞書は、
これらのボリュームとは別に管理されます。

### データ削除に関する注意

> **警告**
>
> `docker compose down -v` を実行すると、
> Composeで管理されている名前付きボリュームも削除されます。
>
> 音声モデルやユーザー辞書などを保持したい場合は、
> `-v` を付けないでください。

Dockerボリュームの削除や、
未使用ボリュームの一括削除を行う場合も注意してください。

## 10. データのバックアップ

以下は、標準のCompose構成で作成された
名前付きボリュームをバックアップする方法です。

独自のボリューム名やバインドマウントを使用している場合は、
実際の構成に合わせて読み替えてください。

### バックアップ前の準備

AivisVoiceBridge本体を終了し、
音声エンジンを停止してください。

CPU版:

```bash
docker compose stop
```

NVIDIA GPU版:

```bash
docker compose -f compose.yaml -f compose.gpu.yaml stop
```

データの整合性を保つため、
音声エンジンの動作中にはバックアップしないことを推奨します。

### ボリュームの確認

```bash
docker volume inspect \
  aivisvoicebridge_aivisspeech-data \
  aivisvoicebridge_voicevox-data
```

両方のボリュームが存在することを確認してください。

存在しない場合は、
実際のボリューム名や使用している音声エンジンを確認してください。

### バックアップ先の準備

以下のバックアップ処理は、
同じBashセッションで実行してください。

```bash
umask 077

BACKUP_DIR="$HOME/avb-engine-backup-$(date +%Y%m%d-%H%M%S)"

mkdir -m 700 -- "$BACKUP_DIR"
```

### AivisSpeechのバックアップ

```bash
docker run --rm \
  --pull never \
  --network none \
  --user 0:0 \
  --entrypoint /bin/tar \
  --mount type=volume,source=aivisvoicebridge_aivisspeech-data,target=/data,readonly \
  ghcr.io/aivis-project/aivisspeech-engine:cpu-latest@sha256:d53bf4052ecd86e6bc26b7ce8e6836bd3a16c56d1b9ed09ef47955da367052cd \
  -czf - -C /data . \
  > "$BACKUP_DIR/aivisspeech-data.tar.gz"
```

### VOICEVOXのバックアップ

```bash
docker run --rm \
  --pull never \
  --network none \
  --user 0:0 \
  --entrypoint /bin/tar \
  --mount type=volume,source=aivisvoicebridge_voicevox-data,target=/data,readonly \
  voicevox/voicevox_engine:cpu-0.26.2@sha256:5bab72a79a45f2ad899a531200042800e149670d3b2ad7a5a1d66e5671ddfd3b \
  -czf - -C /data . \
  > "$BACKUP_DIR/voicevox-data.tar.gz"
```

この例では、v1.4.0のCPU版Compose構成で使用する
公式イメージをバックアップ処理にも使用しています。

CPU版イメージがローカルに存在しない場合は、
事前に以下のコマンドで取得してください。

```bash
docker compose pull
```

バックアップ用コンテナにはネットワーク接続を許可せず、
対象のボリュームを読み取り専用でマウントしています。

### バックアップの確認

各バックアップコマンドが正常終了したことを確認してください。

続いて、圧縮ファイルの検査と
チェックサムの作成を行います。

```bash
(
  cd "$BACKUP_DIR" || exit 1

  gzip -t aivisspeech-data.tar.gz &&
  gzip -t voicevox-data.tar.gz &&
  sha256sum \
    aivisspeech-data.tar.gz \
    voicevox-data.tar.gz > SHA256SUMS &&
  sha256sum -c SHA256SUMS
)
```

両方のファイルについて `OK` と表示されることを確認してください。

チェックサムは、
バックアップファイルの破損や変更の検出に利用できます。

実際に復元できることを保証するものではないため、
重要なデータについては復元試験も推奨します。

バックアップ後は必要に応じて、
音声エンジンを再起動してください。

## 11. バックアップからの復元

既存のデータを直接上書きせず、
新しいボリュームへ復元する方法を推奨します。

以下では、`avb-restore` という別のComposeプロジェクトを
使用する例を説明します。

### 復元前の注意

- 信頼できるバックアップのみ使用してください。
- 既存のボリュームは削除しないでください。
- 復元先のボリュームが空であることを確認してください。
- 音声エンジンのバージョンによっては、
  データの互換性に注意が必要です。

### バックアップの確認

`BACKUP_DIR` に実際のバックアップ先を指定してください。

```bash
BACKUP_DIR="$HOME/avb-engine-backup-YYYYMMDD-HHMMSS"
```

```bash
(
  cd "$BACKUP_DIR" || exit 1
  sha256sum -c SHA256SUMS
)
```

チェックサムの確認に失敗した場合は、
そのバックアップを使用しないでください。

### 復元先の確認

```bash
docker volume ls
docker compose -p avb-restore ps -a
```

以下の名前のボリュームや、
同名のComposeプロジェクトが既に存在する場合は、
別の未使用のプロジェクト名を使用してください。

- `avb-restore_aivisspeech-data`
- `avb-restore_voicevox-data`

その場合は、以降のコマンドも読み替えてください。

### 新しいボリュームの準備

```bash
docker compose -p avb-restore create --pull never
```

この操作ではコンテナを作成しますが、
音声エンジンは起動しません。

CPU版のイメージが存在しない場合は、
事前に `docker compose pull` を実行してください。

### AivisSpeechの復元

```bash
docker run --rm -i \
  --pull never \
  --network none \
  --user 0:0 \
  --entrypoint /bin/tar \
  --mount type=volume,source=avb-restore_aivisspeech-data,target=/data \
  ghcr.io/aivis-project/aivisspeech-engine:cpu-latest@sha256:d53bf4052ecd86e6bc26b7ce8e6836bd3a16c56d1b9ed09ef47955da367052cd \
  --numeric-owner --same-owner --same-permissions \
  -xzf - -C /data \
  < "$BACKUP_DIR/aivisspeech-data.tar.gz"
```

### VOICEVOXの復元

```bash
docker run --rm -i \
  --pull never \
  --network none \
  --user 0:0 \
  --entrypoint /bin/tar \
  --mount type=volume,source=avb-restore_voicevox-data,target=/data \
  voicevox/voicevox_engine:cpu-0.26.2@sha256:5bab72a79a45f2ad899a531200042800e149670d3b2ad7a5a1d66e5671ddfd3b \
  --numeric-owner --same-owner --same-permissions \
  -xzf - -C /data \
  < "$BACKUP_DIR/voicevox-data.tar.gz"
```

各コマンドが正常終了したことを確認してください。

### 復元した音声エンジンの起動

既存の音声エンジンが標準ポートを使用している場合は、
先に停止してください。

復元した音声エンジンを起動します。

```bash
docker compose -p avb-restore up -d --pull never
```

### 復元後の確認

- 初期化用サービスが正常終了している
- 音声エンジンが正常起動している
- 音声モデルや話者が利用できる
- ユーザー辞書が保持されている
- 音声合成が正常に動作する

復元試験が終了したら、以下のコマンドで停止できます。

```bash
docker compose -p avb-restore stop
```

復元した環境を継続利用する場合は、
以降も `-p avb-restore` を指定して管理してください。

既存のデータを削除する必要はありません。

## 12. 旧Dockerリポジトリからの移行

以前は、音声エンジンごとに
個別のDockerリポジトリを公開していました。

- [aivisspeech-engine-docker](https://github.com/tobiishundei/aivisspeech-engine-docker)
- [aivisspeech-engine-gpu-docker](https://github.com/tobiishundei/aivisspeech-engine-gpu-docker)
- [voicevox-engine-docker](https://github.com/tobiishundei/voicevox-engine-docker)
- [voicevox-engine-gpu-docker](https://github.com/tobiishundei/voicevox-engine-gpu-docker)

v1.4.0では、
これらの音声エンジンの導入・管理方法を
AivisVoiceBridgeのCompose構成に統合しています。

既存の環境が正常に動作している場合は、
直ちに移行する必要はありません。

### 移行時の注意事項

旧環境と新環境では、
データの保存方法が異なる場合があります。

移行前に以下の項目を確認してください。

- 使用しているDockerイメージとバージョン
- コンテナのポート設定
- 音声モデルの保存先
- ユーザー辞書の保存先
- ボリュームやバインドマウントの設定
- ファイルの所有者とアクセス権限
- 他のアプリケーションからの接続設定

### 推奨する移行手順

1. 既存の構成とデータの保存先を確認する。
2. 音声モデルや辞書などをバックアップする。
3. 既存の音声エンジンを停止する。
4. 新しいCompose構成のデータ領域を準備する。
5. 必要なデータを新しい環境へ移行する。
6. 新しい音声エンジンを起動する。
7. 話者、辞書、音声合成などを確認する。
8. AivisVoiceBridgeや他のアプリケーションからの接続を確認する。

移行元の構成によって具体的な操作が異なるため、
自動移行スクリプトは提供していません。

新しい環境で正常に動作することを確認するまで、
旧環境のコンテナやデータは保持してください。

## 13. FedoraとSELinux

Fedora Linux 45では、
SELinuxをEnforcingに維持した状態で、
CPU版の音声エンジンの動作確認を行っています。

SELinuxを無効化する必要はありません。

### DockerのSELinux対応

ホスト側でSELinuxが有効になっていても、
DockerがSELinuxによるコンテナの分離を
利用しているとは限りません。

以下のコマンドで確認できます。

```bash
getenforce
docker info --format '{{json .SecurityOptions}}'
```

Dockerのセキュリティオプションに
`name=selinux` が含まれているか確認してください。

### SELinux対応の有効化

DockerのSELinux対応を有効にする場合は、
`/etc/docker/daemon.json` の設定に
以下の項目を追加します。

```json
{
  "selinux-enabled": true
}
```

これは設定例です。

既存の設定ファイルがある場合は、
ファイル全体を上書きせず、
既存の設定を保持したまま項目を追加してください。

設定内容は以下のコマンドで検証できます。

```bash
sudo dockerd --validate --config-file=/etc/docker/daemon.json
```

Dockerサービスの再起動は、
他のDockerコンテナにも影響する可能性があります。

稼働中のサービスへの影響を確認し、
適切なタイミングで実施してください。

設定変更後は必要に応じて、
既存のコンテナを再作成してください。

AivisVoiceBridgeのインストーラーは、
DockerやSELinuxの設定を自動変更しません。

## 14. Dockerイメージのバージョン管理

Composeファイルでは、
公式Dockerイメージをダイジェストで固定しています。

v1.4.0で使用するイメージは以下のとおりです。

| 音声エンジン | CPU版タグ | NVIDIA GPU版タグ |
| --- | --- | --- |
| AivisSpeech | `cpu-latest` | `nvidia-latest` |
| VOICEVOX | `cpu-0.26.2` | `nvidia-0.26.2` |

実際に使用するイメージは、
タグに加えて `sha256` ダイジェストで指定しています。

AivisSpeechのタグには `latest` が含まれますが、
Composeファイル内のダイジェストを変更しない限り、
異なる内容のイメージへ自動更新されることはありません。

ただし、音声エンジンが外部から取得する音声モデルなどは、
Dockerイメージのダイジェスト固定とは別に管理されます。

音声エンジンの更新時には、
データの互換性や動作を確認する必要があります。

AivisVoiceBridgeのインストーラーは、
Dockerイメージを自動更新しません。

## 15. セキュリティ上の注意事項

標準のCompose構成では、
音声エンジンの公開ポートを
ホストのループバックアドレスに限定しています。

- AivisSpeech: `127.0.0.1:10101`
- VOICEVOX: `127.0.0.1:50021`

音声エンジンのAPIをインターネットへ
直接公開しないでください。

初期化用コンテナには、
データ領域の所有者を設定するために必要な権限のみを
付与しています。

また、初期化用コンテナのネットワーク接続は無効化しています。

音声エンジン本体には、
特権コンテナの設定やDockerソケットのマウントを
行っていません。

ただし、これらの設定によって
すべてのセキュリティ上のリスクがなくなるわけではありません。

Docker、OS、GPUドライバーなども適切に管理してください。

詳細については[セキュリティ](security.md)を参照してください。

## 16. 関連リンク

- [AivisSpeech Engine](https://github.com/Aivis-Project/AivisSpeech-Engine)
- [VOICEVOX Engine](https://github.com/VOICEVOX/voicevox_engine)
- [Docker公式ドキュメント](https://docs.docker.com/)
- [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/)

---

[READMEに戻る](../README.md)
