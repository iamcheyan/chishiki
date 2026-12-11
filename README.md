# Docsify ドキュメントサイト - デプロイと使用方法

このリポジトリは、`docs` ディレクトリ配下の Markdown ファイルを Docsify で表示するためのドキュメントサイトです。  
`bin/app.py` スクリプトにより、サイドバーの自動生成・画像整理・検索インデックス生成を行えます。

![](assets/2025-11-28-10-22-57.png)

---

## 目次

- [前提環境](#前提環境)
- [初回セットアップ（デプロイ）](#初回セットアップデプロイ)
- [基本的な使用方法](#基本的な使用方法)
- [app.py の機能詳細](#apppy-の機能詳細)
- [よく使うコマンド例](#よく使うコマンド例)
- [トラブルシューティング](#トラブルシューティング)

---

## テンプレート更新のリリース管理

`bin/.template-manifest.json` はオンライン更新対象のファイルと SHA-256 を記録します。`web/` 内の全ファイルと、`scripts/generate_template_manifest.py` の `BIN_TEMPLATES` に明示された `bin/` のファイルが対象です。`bin/app.py` と `bin/template_update_bootstrap.py` は対象外です。ファイル名は更新器が受け付ける形式に従い、シンボリックリンクは使用できません。

対象ファイルの追加・変更・削除時は、必要に応じて `BIN_TEMPLATES` も編集し、リポジトリのルートで次を実行します。

```bash
python3 scripts/generate_template_manifest.py
python3 scripts/generate_template_manifest.py --check
```

生成は既存の `revision` などのメタデータを保持し、`hashes` を更新します。`--check` は書き込まず、追加・削除・ハッシュ不一致を表示して失敗します。リリース担当者は対象ファイルと生成結果を確認し、同じ変更に含めてください。GitHub Actions は push と pull request ごとに検証します。ローカルの pre-commit フックはインストールを各開発者に依存するため、必須の保証にはしていません。保護されたブランチでマージを阻止するには、リポジトリ設定でこのチェックを必須にしてください。

清単からの削除が生成できても、既存インストールからの自動削除が可能とは限りません。更新器の互換性を確認し、対応していない場合は手動アップグレード手順を用意してください。

---

## 前提環境

- **Python 3.10 以上**（Windows、macOS、Linux）。仮想環境には Python の `venv` と `pip` を使います。
- Debian / Ubuntu では必要に応じて `sudo apt install python3 python3-venv python3-pip` を実行してください。macOS では Python 3 をインストールし、`python3 --version` で確認してください。
- Windows では [python.org](https://www.python.org/downloads/windows/) などから Python をインストールし、PowerShell で `py --version` を確認してください。

現在の Chishiki は Python 標準ライブラリのみを使用するため、[requirements.txt](requirements.txt) にインストール対象の外部パッケージはありません。Node.js / npm も通常の起動には不要です。オンライン更新には GitHub への HTTPS 接続が必要です。

---

## 初回セットアップ（デプロイ）

### 1. リポジトリのクローンまたはダウンロード

```bash
# 既にリポジトリがある場合はスキップ
cd chishiki
```

### 2. Python の依存関係を準備

#### Linux / macOS

リポジトリのルートで次を実行します。仮想環境は任意ですが、他の Python プロジェクトとの分離に便利です。

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
```

#### Windows PowerShell

リポジトリのルートで実行します。仮想環境の Python を直接指定するため、PowerShell の実行ポリシーを変更する必要はありません。

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe bin/app.py --host 127.0.0.1 --port 8850
```

ブラウザで `http://127.0.0.1:8850/` を開き、停止には `Ctrl+C` を押します。別のドキュメントディレクトリは `--docs-dir "C:\path\to\docs"` で指定できます。`py` が使えない場合は、インストール済みの Python 3.10 以上を `python` などで指定してください。

現在の `requirements.txt` は外部パッケージなしのため、インストールコマンドは何もインストールしません。仮想環境を使わない場合、Python 3.10 以上だけで起動できます。Windows 対応は CI で検証中です。リンク作成の権限やファイルシステムに依存するテストがあるため、実行環境によっては失敗する場合があります。

### 3. 初回起動（Linux / macOS）

Windows では上記 PowerShell の起動コマンドを使用してください。

```bash
python3 bin/app.py --host 127.0.0.1 --port 8850
```

ブラウザで `http://127.0.0.1:8850/` を開きます。`--docs-dir /path/to/docs` を指定すると別のドキュメントディレクトリを使用できます。停止するには `Ctrl+C` を押します。仮想環境を終了するときは `deactivate` を実行してください。

オンライン更新は既定で `localhost` と `127.0.0.1` から許可されます。
リバースプロキシ経由で使用する場合は、ブラウザに表示される正確なオリジンを指定し、
プロキシから元の `Host` ヘッダーを転送してください（複数指定可）。

```bash
python3 bin/app.py --allowed-origin https://kb.example.com
```

この設定は更新 API の信頼先を指定するもので、サイトへのアクセス認証ではありません。

オンライン更新は上流のマニフェストに記載されたアプリファイルを管理します。既存の管理対象にローカル変更がある場合や、新規対象と既存ファイルが衝突する場合は中止します。上流から削除された管理対象も、ローカル変更がない場合に限り削除します。ドキュメントと重なるパスは対象にできません。新規ファイルに必要なディレクトリは安全に作成されます。対象は `bin/` と `web/` の安全な名前に限られ、起動・復旧用の `bin/app.py` と `bin/template_update_bootstrap.py` はオンライン更新されません。

**旧版からの移行:** 旧版の復旧プログラムは固定ファイル一覧しか扱えないため、動的一覧対応版への初回移行はオンライン更新ではできません。サービスを停止し、旧版の `bin/template_update_bootstrap.py` を使って `recover(プロジェクトルート)` を実行して未完了の更新を復旧してください。次に管理対象のローカル変更を確認・バックアップし、信頼できる同一リリースから `bin/template_update_bootstrap.py`、`bin/template_update.py` と、その版に対応する管理対象ファイルおよび `bin/.template-manifest.json` を手動で配置してください。配置前にマニフェストの各 SHA-256 とファイルを照合し、ドキュメントや未管理ファイルを上書きしないでください。バックアップを保持したまま起動・動作を確認します。以降の更新もブートストラップ自体の変更には同様の手動移行が必要です。

初回実行時、`bin/app.py` は以下を自動実行します：

- `docs` 配下の Markdown ファイルを走査
- `_sidebar.md` を自動生成
- 各 Markdown ファイルの画像を `<basename>_assets/` に整理
- 検索インデックスを生成
- Docsify サーバを起動

### 4. ブラウザでアクセス

起動後、以下の URL でアクセスできます：

- **http://127.0.0.1:8850/**（既定値。`--host` と `--port` で変更可能）

---

## 基本的な使用方法

### 日常的な起動

ドキュメントを編集・追加した後、以下のコマンドでサイトを起動します：

```bash
python bin/app.py
```

このコマンドで以下が自動実行されます：

1. サイドバー（`_sidebar.md`）の再生成
2. 画像の整理（各 Markdown ごとに `<basename>_assets/` に配置）
3. 検索インデックスの更新
4. Docsify サーバの起動

> **補足**: ドキュメントディレクトリは既定で `docs/` を使用します。  
> 必要に応じて `--docs-dir` で指定できます（例: `python bin/app.py --docs-dir ./docs`）。

### ドキュメントの追加方法

1. `docs` 配下に Markdown ファイル（`.md`）を追加
2. ファイルの先頭に見出し（`# タイトル`）を記述
3. `python bin/app.py` を実行

サイドバーには、ディレクトリ構造に基づいて自動的に追加されます。

### 画像の追加方法

1. 画像ファイルを `docs/assets/` または各 Markdown と同じディレクトリに配置
2. Markdown 内で `![](assets/画像名.png)` のように記述
3. `python bin/app.py` を実行すると、画像が自動的に `<basename>_assets/` に整理されます

---

## `app.py` の機能詳細

### 自動実行される機能

`bin/app.py` を実行すると、常に以下が実行されます：

- **サイドバー生成**: `docs` 配下の Markdown から `_sidebar.md` を自動生成
- **画像整理**: 各 Markdown ファイルの画像を `<basename>_assets/` に整理
- **検索インデックス生成**: ローカル検索用のインデックスを更新
- **検索キャッシュリセット**: 検索結果のキャッシュをリセット

### オプション機能

#### 1. `--no-serve`: サーバを起動しない

サイドバーの生成のみを行い、サーバは起動しません。

```bash
python bin/app.py --no-serve
```

**用途**: コミット前にサイドバーだけ更新したい場合

---

#### 2. `--clean-assets` / `--clean`: 未使用画像の削除

`docs` 配下のすべての Markdown を走査し、参照されていない `assets/` 配下の画像を削除します。

```bash
# 未使用画像を削除してからサーバ起動
python bin/app.py --clean-assets

# 未使用画像を削除するだけ（サーバは起動しない）
python bin/app.py --clean-assets --no-serve
```

**判定方法**:
- Markdown 内の `![](assets/xxx.png)` などの画像記法を解析
- `assets/` 以下に存在するが、どの Markdown からも参照されていないファイルを削除
- HTTP(S) URL の画像は対象外

---

## よく使うコマンド例

| 用途 | コマンド |
|------|----------|
| **通常起動** | `python bin/app.py` |
| **サイドバー更新のみ** | `python bin/app.py --no-serve` |
| **未使用画像削除＋起動** | `python bin/app.py --clean-assets` |
| **未使用画像削除のみ** | `python bin/app.py --clean-assets --no-serve` |
> **注意**: オプションは順不同で指定できます。

---

## テストと CI

リポジトリのルートから、既存の unittest とテンプレートの清単検証を実行できます。

```bash
python -m unittest discover -s bin -p 'test*.py' -v
python scripts/generate_template_manifest.py --check
```

Windows PowerShell では `python` の代わりに `.\.venv\Scripts\python.exe` を使用できます。GitHub Actions は Windows、macOS、Linux の Python 3.10 と 3.12 で両方を実行します。テストにはシンボリックリンク作成が含まれます。Windows では開発者モードまたは適切な権限が必要です。`run.sh` と同梱の systemd サービスは Unix 向けなので、Windows では上記の Python コマンドを使用してください。

---

## トラブルシューティング

### `npx: command not found` エラー

**原因**: Node.js / npm がインストールされていない、または PATH に含まれていない

**解決方法**:
```bash
# Node.js をインストール（例：Ubuntu/Debian）
sudo apt update
sudo apt install nodejs npm

# または、Docsify CLI をグローバルにインストール
npm install -g docsify-cli
```

> **注意**: Node.js がなくても、Python の簡易 HTTP サーバで起動できるため、このエラーは無視しても問題ありません。

---

### サイドバーが更新されない

**原因**: `_sidebar.md` が手動で編集されている可能性

**解決方法**: `_sidebar.md` は自動生成されるため、手動で編集しないでください。  
`python bin/app.py` を実行すると、常に最新の状態に更新されます。

---

### 画像が表示されない

**原因**: 画像パスが正しくない、または画像ファイルが存在しない

**解決方法**:
1. Markdown 内の画像パスを確認（`![](assets/xxx.png)` など）
2. `python bin/app.py` を実行して画像を整理
3. ブラウザの開発者ツールで画像の読み込みエラーを確認

---

### 検索が機能しない

**原因**: 検索インデックスが生成されていない

**解決方法**: `python bin/app.py` を実行すると、検索インデックスが自動生成されます。  
`bin/build_search_index.py` が存在することを確認してください。

---

## 補足情報

### ディレクトリ構造について

- **`docs/`**: Docsify サイトのルートディレクトリ
- **`docs/_sidebar.md`**: サイドバー（自動生成、手動編集不可）
- **`docs/assets/`**: 共有画像ファイル
- **`<basename>_assets/`**: 各 Markdown ファイル専用の画像ディレクトリ（自動生成）

### 画像の整理について

`bin/app.py` は各 Markdown ファイルの画像を以下のように整理します：

- 元の画像: `docs/assets/画像.png`
- 整理後: `docs/個人メモ/基本情報_assets/画像.png`（Markdown が `基本情報.md` の場合）

これにより、各ドキュメントの画像が独立して管理されます。

---

この `README.md` と `bin/app.py` により、ドキュメントの編集、整理、検索インデックス生成を実行できます。
