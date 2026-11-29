# CHANGELOG

AivisVoiceBridgeの主な変更履歴を記録します。

このファイルの形式は、[Keep a Changelog](https://keepachangelog.com/ja/1.1.0/)を参考にしています。

## [Unreleased]

## [1.4.0] - 2026-11-29

### 概要

v1.4.0では、Linux環境における導入方法の改善、
音声エンジンの管理方法の統合、
Twitch認証情報の保護、
セキュリティ対策およびドキュメントの整備を行いました。

今後の機能追加や継続的な開発に向けて、
アプリケーションの導入・運用基盤を整備するリリースです。

### Added（追加）

#### Linux用インストーラー

- `install.sh` を追加
- uvを使用したPython実行環境の構築
- Python 3.14の自動取得
- ロックファイルに基づく依存関係のインストール
- Pythonパッケージの動作確認
- PortAudioおよびTkinterの動作確認
- 設定ファイルが存在しない場合の初期設定ファイルの作成
- 既存の設定ファイルを保持する処理
- DockerおよびDocker Composeの利用可否の確認
- NVIDIA GPUの検出とGPU構成の案内
- playerctlの利用可否の確認
- UbuntuおよびFedora向けの依存パッケージ導入案内

Docker、GPUドライバー、OSパッケージなどは
インストーラーによって自動的に導入されません。

#### Linux用アンインストーラー

- `uninstall.sh` を追加
- Python仮想環境を安全に削除する処理
- 削除前の対象確認と利用者への確認
- シンボリックリンクになっている仮想環境の削除を拒否
- 既存の設定、認証トークン、辞書、
  音声エンジンのデータを保持する構成

#### Docker Composeによる音声エンジン管理

- `compose.yaml` を追加
- `compose.gpu.yaml` を追加
- AivisSpeech EngineとVOICEVOX Engineの管理方法を統合
- CPU構成に対応
- NVIDIA GPU構成に対応
- 音声エンジンごとのDockerボリュームによるデータの永続化
- 初期化用サービスによるデータ領域の所有者設定
- CPU構成とNVIDIA GPU構成での永続データの共有
- OS再起動後の音声エンジンの自動起動に対応

既存の音声エンジンを引き続き使用することもできます。

#### 楽曲情報の自動投稿（実験的機能）

- playerctlを使用した楽曲情報の取得
- 対応する音楽プレイヤーの再生状態の監視
- アーティスト名、楽曲名、アルバム名の取得
- Twitchチャットへの楽曲情報の自動投稿
- 同一楽曲情報の重複投稿を抑制する処理
- playerctlが利用できない場合などの例外処理

この機能は実験的な機能です。

すべての音楽プレイヤーや動作環境への対応を
保証するものではありません。

#### ドキュメント

READMEを簡潔な導入案内として再構成し、
詳細な説明を個別のドキュメントへ分離しました。

以下のドキュメントを追加しました。

- [インストールガイド](docs/installation.md)
- [音声エンジンガイド](docs/tts-engines.md)
- [OBS設定ガイド](docs/obs-setup.md)
- [Twitch設定ガイド](docs/twitch-setup.md)
- [設定ガイド](docs/configuration.md)
- [トラブルシューティング](docs/troubleshooting.md)
- [セキュリティガイド](docs/security.md)
- CHANGELOG.md

### Changed（変更）

#### Python実行環境と依存関係の管理

- uvを使用する導入方法へ変更
- `pyproject.toml` によるプロジェクト情報の管理
- `uv.lock` による依存関係の管理
- Python 3.14を使用する構成へ統一
- OS標準のPythonに依存しない実行環境の構築

従来の手動による仮想環境の作成やpipによる
依存関係のインストールに代わり、
Linux用インストーラーを推奨する構成としました。

#### 音声エンジンの導入方法

従来は個別のリポジトリで案内していた
音声エンジンのDocker構成を、
AivisVoiceBridgeのリポジトリ内へ統合しました。

音声エンジンの導入と管理には、
付属のDocker Compose構成を推奨します。

#### 音声出力テスト

- OBSの設定確認を前提としないテストへ変更
- テスト音声の文章を変更
- 音声合成と音声出力の確認を目的とした説明へ変更

音声出力テストには、
Twitchへの接続やOBSの起動は必要ありません。

#### OBSとの連携に関する案内

- Linux環境でのOBS連携方法を見直し
- Flathub版OBS Studioの利用を推奨
- PipeWire Audio Captureを使用する方法を案内
- 標準の常時維持型音声ストリームを使用する方法を整理

既存の音声出力方式について、
今回のリリースでは大規模な変更を行っていません。

#### 開発およびサポート対象

v1.4.0以降は、Linuxを主な開発および
サポート対象とします。

Ubuntuを主な開発・検証環境とし、
Fedoraについても動作確認を行います。

Windows向けの既存コードは可能な範囲で保持しますが、
v1.4.0ではWindows環境での動作確認を行っていません。

Windows環境での動作、互換性、
セキュリティ対策については保証しません。

### Fixed（修正）

#### 音声出力テスト

- 基本音声エンジンの設定と役割別音声設定が
  異なる場合に、正しい音声エンジンが
  選択されない問題を修正
- 通常ユーザーの音声プロフィールに指定された
  音声エンジンを使用するように修正

#### Twitch認証

- Twitch認証情報が未設定の状態で
  接続処理が開始される問題を修正
- 不正な形式の保存済みトークンを処理する方法を改善
- 再認証が必要な場合の処理を改善
- ブラウザ認証の中断時にも
  認証用サーバーの停止処理を実行するように改善

#### Docker Compose

- 音声エンジンの永続データ領域の
  アクセス権限に関する問題へ対応
- 初期化用サービスのセキュリティオプションを
  非推奨ではない記述形式へ修正

### Security（セキュリティ）

#### Twitch認証情報の事前検証

- Client IDおよびClient Secretの未設定を検出
- 空の値や公開用設定例の仮の値を検出
- 不正な設定を検出した場合は、
  Twitchへの接続前に処理を停止

#### 認証エラーからの機密情報漏えい対策

- Twitch API接続時の例外処理を改善
- Twitchユーザー認証時の例外処理を改善
- 認証情報を含む可能性がある例外メッセージを
  安全性に配慮したメッセージへ置換

#### 機密ファイルの保護

- 機密ファイル用の共通保存処理を追加
- Linux上で対象ファイルのアクセス権限を600に制限
- 既存の機密ファイルのアクセス権限を保護
- シンボリックリンクや通常ファイル以外を拒否
- POSIX環境での `O_NOFOLLOW` の使用
- 同一ディレクトリ内での一時ファイル作成
- ファイルデータの同期処理
- アトミックなファイル置換
- 一時ファイルの後処理
- 設定ファイルのバックアップに対する権限保護

#### Twitchトークンの保護

- 専用のトークン管理処理を追加
- 既存トークンの読み込み時にアクセス権限を保護
- トークンのJSON形式と内容を確認
- 新規認証時に共通の機密ファイル保存処理を使用
- トークン自動更新時にも共通の保存処理を使用
- 再認証前のトークンバックアップを保護
- 認証用サーバーの待ち受け先を
  `127.0.0.1` に限定

#### Docker構成のセキュリティ

- 公式Dockerイメージを使用
- DockerイメージをSHA-256ダイジェストで固定
- 音声エンジンのホスト側公開ポートを
  ループバックアドレスに限定
- 特権コンテナを使用しない構成
- Dockerソケットをマウントしない構成
- 初期化用サービスのネットワークを無効化
- 初期化用サービスのLinux Capabilityを制限
- 初期化用サービスに
  `no-new-privileges=true` を設定

#### FedoraおよびSELinux

- SELinuxをEnforcingに維持した環境での動作確認
- DockerのSELinux連携を有効にした環境での動作確認
- firewalldが稼働している環境での動作確認

SELinuxやファイアウォールを無効化することなく、
付属のCPU構成を使用できることを確認しました。

セキュリティ対策の詳細と制限事項については、
[セキュリティガイド](docs/security.md)を参照してください。

### 動作確認環境

#### Ubuntu 26.04

- uvによるPython実行環境の構築
- インストールおよびアンインストール
- CPU構成の音声エンジン
- NVIDIA GPU構成の音声エンジン
- Dockerボリュームの永続化
- Dockerボリュームのバックアップと復元
- CPU構成とNVIDIA GPU構成の切り替え
- Web UIによる設定操作
- AivisSpeech Engineによる音声合成
- VOICEVOX Engineによる音声合成
- Twitch認証とコメント読み上げ
- Twitch再認証
- 機密ファイルのアクセス権限保護
- 楽曲情報の自動投稿
- OBS StudioとPipeWire Audio Captureによる音声取得

#### Fedora 45

- uv未導入環境からの新規インストール
- OS標準Pythonを維持したPython実行環境の構築
- Docker未導入環境での動作確認
- Dockerへのアクセス権限に応じたインストーラーの案内
- CPU構成の音声エンジン
- SELinux連携を有効にしたDocker環境
- Web UIによる設定操作
- AivisSpeech Engineによる音声合成
- VOICEVOX Engineによる音声合成
- Twitch認証とコメント読み上げ
- 起動時のアクセストークン更新
- Twitch再認証と認証の中断
- 機密ファイルのアクセス権限保護
- アンインストール時の既存データ保持
- 再インストール後の動作
- OS再起動後の音声エンジンの自動起動
- OS再起動後の永続データの保持

### 既知の制限事項

- Windows環境は動作確認の対象外です。
- 付属のGPU構成はNVIDIA GPUを対象としています。
- AMD GPUおよびIntel GPUによる
  音声合成の高速化には対応していません。
- Web UIはローカル環境での使用を前提としています。
- Web UIからTwitch認証情報の取得を
  完結させることはできません。
- TwitchのRedirect URI設定を変更しても、
  現在の認証処理には反映されません。
- 設定ファイルや認証トークンは暗号化していません。
- 機密ファイルの同時書き込みに対する
  排他制御は実装していません。
- 長時間稼働中のトークン自動更新や、
  リフレッシュトークン自体の更新については、
  十分な実機検証を完了していません。
- 楽曲情報の自動投稿は実験的な機能です。
- OBS上では音声出力がPythonのプロセス名などで
  表示される場合があります。
- Fedora環境でのOBS連携および
  実際のライブ配信中の動作は未検証です。

その他の検証上の制限については、
[セキュリティガイド](docs/security.md)を参照してください。

### v1.3.0から更新する場合

更新前に、既存の設定ファイル、
Twitch認証トークン、辞書、
音声エンジンのデータをバックアップしてください。

既存の音声エンジンから付属のDocker Compose構成へ
移行する場合は、音声モデルやユーザー辞書の
保存場所を確認してください。

詳細は以下のドキュメントを参照してください。

- [インストールガイド](docs/installation.md)
- [音声エンジンガイド](docs/tts-engines.md)

## [1.3.0]

v1.4.0以前のリリースです。

当時の機能、設定方法および動作環境については、
v1.3.0のREADMEおよびリリース情報を参照してください。

- [v1.3.0 README](https://github.com/tobiishundei/AivisVoiceBridge/blob/v1.3.0/README.md)
- [v1.3.0 リリース情報](https://github.com/tobiishundei/AivisVoiceBridge/releases/tag/v1.3.0)

## 過去のリリース

v1.2.0以前の変更履歴については、
各バージョンのリリース情報およびGitの履歴を参照してください。

- [リリース一覧](https://github.com/tobiishundei/AivisVoiceBridge/releases)
- [タグ一覧](https://github.com/tobiishundei/AivisVoiceBridge/tags)

[Unreleased]: https://github.com/tobiishundei/AivisVoiceBridge/compare/v1.4.0...HEAD
[1.4.0]: https://github.com/tobiishundei/AivisVoiceBridge/compare/v1.3.0...v1.4.0
[1.3.0]: https://github.com/tobiishundei/AivisVoiceBridge/releases/tag/v1.3.0
