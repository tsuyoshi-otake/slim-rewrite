# slim-rewrite

同じ処理が何度も書かれたファイルを見つけ、挙動を変えずに**次の変更で読む量が減る形**へ書き直すスキルです。Claude Code と Codex で使えます。Windows でそのまま動き、管理者権限、WSL、Docker は不要です。

*A Windows-native skill for Claude Code and Codex. It finds files that state the same rule many times, rewrites them so that the next change needs less reading, and gives you a patch only when the original's own checks still pass and two blind readers prefer the result.*

## 向いているファイルは多くありません

目的は token の削減ではなく、IRV(Issue Reading Volume。1 つの変更を理解し、直し、確かめるために読む量)を減らすことです。実際のコードで試した 2 件は、どちらもテストにすべて合格しましたが、結果は正反対でした。

| ファイル | 繰り返しの割合 | token | IRV(Claude) | IRV(Codex) | 評価 |
|---|---|---|---|---|---|
| 検査の羅列(TypeScript、523 行) | 14% | 8% 減 | **10% 増** | **13% 増** | 読みにくくなり、採用しなかった |
| 設定の読み書き(Rust、本体 399 行) | 44% | 42% 減 | **47% 減** | **7% 減**(直す箇所は 37% 減) | 7 か所の重複が 1 か所になった |

1 件目は、見比べた 4 回のうち 3 回が書き直しのほうを好みました。好みだけで決めず、読む量を数えるのはこのためです。

この結果をもとに、向かないファイルにはモデルを使う前に「やめたほうがよい」と答えるようにしました。基準の数値(繰り返し 25%、IRV の減少 10%、直す箇所の減少 25%)は、この 2 件と、定数をまとめただけの小さな変更 1 件から決めた目安です。

重複が見てすぐ分かる程度なら、普通にリファクタリングを頼むほうが安く済みます。

## 仕組み

0. 繰り返しの割合と変更の頻度から、候補のファイルを挙げます。モデルは使わず、数秒で終わります。候補がなければここで終わりです。

1. 元の commit を固定し、元のテスト結果を「正解」として記録します。
2. 元のコードをわざと 1 か所ずつ壊し、テストが気づくかを調べます。気づかないファイルは書き直しません。
3. 別の AI セッションが、テストを見ずに書き直します。
4. ネットワークのない sandbox で元のテストを実行し、違いがあれば書いた側に返します。
5. 合格したら、別の AI セッション 2 つが新旧を見比べます。どちらが新しいかは伏せ、見せる順番も逆にします。それぞれが、起こりそうな変更 3 つについて、読む必要のある行と直す箇所を挙げ、script が合計します。
6. 2 つとも書き直しのほうを選び、読む量が減ったときだけ `result.patch` を出します。減り方が 10% 未満で、直す箇所の減り方も 25% 未満なら「効果が小さい」と報告します。元のリポジトリは変更しません。

設計の意図、目的、理由、単位、安全上の注意を書いたコメントは残します。コードを言い直しただけのコメントと、コメントアウトされた古いコードは消します。残すべきコメントが消えていないかは、見比べる側が指摘します。元のコメントと一致し、書き直したコードのどのコメントにもなければ、不採用の理由になります。はっきりしない指摘は報告に載せます。見落としもあるので、patch を読むときに確かめてください。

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

- Claude Code: `/slim-rewrite <リポジトリ>`(候補を挙げるところから)、または `/slim-rewrite <リポジトリ> <ファイル>`
- Codex: `danger-full-access` のセッションで `$slim-rewrite`。script が自分で sandbox を起動するため、sandbox の中からは動きません。

最初は「候補を挙げるだけ」と頼んでください。script を直接使うなら `python scripts\slim.py <リポジトリ> --survey` です。次に「`--baseline` だけ」と頼むと、書き直しをせずに、テストが十分かどうかを調べます。job ファイルの書き方と、Rust、.NET、C++、Node の設定例は [SKILL.md](skills/slim-rewrite/SKILL.md) にあります。

書くモデルの初期値は Claude が `claude-opus-5-6`、Codex が `config.toml` の `model` で、effort はどちらも `xhigh` です。**モデルの利用料がかかります。** 書く側 1 回と見比べる側 2 回が最低限で、やり直しがあれば増えます。上の Rust の例では Claude で 1.14 USD でした。1 回の上限の初期値は Claude が 5 USD、Codex が 50 万 token です。Codex の上限は、セッションとセッションの間にだけ確認します。

## 限界

- **IRV は見積もりです。** 起こりそうな変更と読む行を選ぶのはモデルです。同じ変更でも測るたびに値が変わるため(上の Rust の例では、Claude で 33〜51% 減)、必ず 2 回の合計で判断します。どちらが新しいかは伝えませんが、コードの内容から推測されることはあります。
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
