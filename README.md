# slim-rewrite

既存コードを、同じ挙動のまま短く書き直すスキルです。Claude Code と Codex で使えます。Windows でそのまま動き、管理者権限、WSL、Docker は不要です。

*A Windows-native skill for Claude Code and Codex. It rewrites selected files into less code and gives you a patch only when the original's own checks still pass.*

## 仕組み

1. 元の commit を固定し、元のテスト結果を「正解」として記録します。
2. 元のコードをわざと 1 か所ずつ壊し、テストが気づくかを調べます。気づかないファイルは書き直しません。
3. 別の AI セッションが、テストを見ずに書き直します。
4. ネットワークのない sandbox で元のテストを実行し、違いがあれば書いた側に返します。
5. すべて一致し、短くなったときだけ `result.patch` を出します。元のリポジトリは変更しません。

書く側と検査の sandbox は、実行のたびに、または初回に「外へ出られないか」を実際に試します。確かめられなければ何も実行しません。

## 必要なもの

- Windows 11
- Codex CLI(0.179.0 で確認。Claude に書かせる場合も、検査の sandbox に使います)
- Claude Code(Claude に書かせる場合)
- Git、Python 3.13 以降(追加パッケージは不要)

## 入れ方

```powershell
git clone https://github.com/tsuyoshi-otake/slim-rewrite.git
New-Item -ItemType Directory -Force "$HOME\.claude\skills" | Out-Null
Copy-Item -Recurse -Force slim-rewrite\skills\slim-rewrite "$HOME\.claude\skills"
```

Codex でも使う場合は、次も実行します。手順と script は上のフォルダのものを共用します。

```powershell
New-Item -ItemType Directory -Force "$HOME\.codex\skills" | Out-Null
Copy-Item -Recurse -Force slim-rewrite\codex\slim-rewrite "$HOME\.codex\skills"
```

更新するときは、`git -C slim-rewrite pull` のあとに、上の `New-Item` と `Copy-Item` の行をもう一度実行します。

## 使い方

- Claude Code: `/slim-rewrite <リポジトリ> <ファイル>`
- Codex: `danger-full-access` のセッションで `$slim-rewrite`。script が自分で sandbox を起動するため、sandbox の中からは動きません。

最初は「`--baseline` だけ」と頼んでください。書き直しをせず、対象にできるファイルだけを調べます。job ファイルの書き方と、Rust、.NET、C++、Node の設定例は [SKILL.md](skills/slim-rewrite/SKILL.md) にあります。

書くモデルの初期値は Claude が `claude-opus-5-6`、Codex が `config.toml` の `model` で、effort はどちらも `xhigh` です。**モデルの利用料がかかります。** 1 回の上限の初期値は Claude が 5 USD、Codex が 50 万 token です。Codex の上限は、書き直しの各回の間にだけ確認します。

## 限界

- **同じと言えるのは、テストが見ている挙動だけです。** 性能、メモリ、見た目は、テストしていなければ分かりません。patch は中身を読んでから適用してください。
- **検査中のコードは、クリップボードを開くことと画面の撮影ができます。** 画面のあるアプリを動かすためです。ネットワークは遮断されますが、失敗したテストの出力は書く側のモデルに渡ります。実行前に、秘密の情報が出ている画面を閉じてください。
- **検査中のコードは、レジストリを読めます。** `setx` や Windows の設定画面で保存した環境変数も含みます。名前が秘密らしい変数(KEY、TOKEN、PASS など)と、パスワード入りの URL は、書く側のモデルに渡す出力から値を取り除きます。8 文字未満の値、変換して出力された値、ほかのレジストリの内容は防げません。
- **Codex に書かせる場合は、書く側もシェルでレジストリを直接読めます。** 指示はしていませんが、技術的には防げません。API キーは、Windows の環境変数に保存しないほうが安全です。Claude に書かせる場合、書く側にシェルはありません。
- **悪意のあるコードは、テストを見分けたり、合格の表示を偽ったりできます。** 多くのテストは、検査されるコードと同じプロセスで動くためです。書く側には禁止していますが、技術的には防げません。
- Claude が書く場合の隔離は、OS ではなく Claude Code のツール制限によるものです。
- job ファイルの `setup` は、sandbox の外で、ネットワークありで動きます。信頼できるリポジトリにだけ使ってください。
- `dotnet test` は loopback を使うため、sandbox では動きません。テストを exe にして実行します。

## 開発

```powershell
cd skills\slim-rewrite
python -m unittest discover -s tests
```

本物の sandbox を使い、モデルは呼びません。

## 参考にしたもの

考え方は [NVlabs/nanolize](https://github.com/NVlabs/nanolize)(Apache-2.0)を参考にしました。コードと文章は使っていません。NVIDIA とは関係ありません。

## License

[MIT](LICENSE)
