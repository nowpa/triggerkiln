# TriggerKiln

**鍛造真的會被觸發的 agent skill。** [English](README.md)
Agent 只憑 `name` 與 `description` 決定是否載入 skill，再照
body 指向的檔案走。TriggerKiln 產生新 skill 骨架，並檢查既有
skill 的靜默損壞：無效名稱、太模糊不會觸發的 description、
死連結、沒複製到的 script、殘留 TODO、疑似密鑰、危險指令、
auto-exec 設定、過寬的工具授權。

零相依 — Python 3.9+ 標準函式庫（CI 測 Ubuntu、Windows、
macOS 上的 3.9 與 3.12，共 6 個 job，皆為 branch protection
必要檢查）。無網路、無遙測，檔案不離開你的機器。

適用 `SKILL.md` agent-skill 資料夾 — Claude Code skills 與相容
loader（Codex / Cursor 類資料夾亦可）使用的格式。它檢查你
要交付的資料夾，不安裝 skill、不連任何 registry。

![終端機示範：檢查 examples/broken-skill 回報 3 個 error 與 4 個 warning（invalid-name、description-too-short、no-trigger-phrasing、no-example、placeholder-left、dead-link、missing-referenced-file）並以 exit 1 結束；檢查 examples/good-skill 回報乾淨並以 exit 0 結束。](docs/demo.gif)

靜態版：[docs/demo.png](docs/demo.png)（相同終端機輸出，給
不想看動畫的讀者）。

| 你想… | 執行 |
|---|---|
| 開新 skill | `python3 triggerkiln.py init my-skill` |
| 交付前檢查 skill | `python3 triggerkiln.py lint path/to/skill` |
| warning 也讓 CI 失敗 | 加 `--strict`（warning 變 exit 1；既有 skill 第一次開通常需要一輪清理） |
| 機器可讀結果 | 加 `--format json` |
| 煙霧測試附帶 Python | `python3 triggerkiln.py test path/to/skill` |
| 比較 skill 觸發重疊 | 尚未推出 — `--check-overlap` 是 roadmap，見英文 README |

## 10 秒看懂

```bash
# clone 追蹤開發分支；固定版本請用下方 release zip。
# 本專案沒有 PyPI 套件 — 不要 `pip install triggerkiln`
# （同名套件不是本專案）。
git clone https://github.com/nowpa/triggerkiln.git
cd triggerkiln
python3 triggerkiln.py lint examples/broken-skill   # exit 1，3 errors / 4 warnings
python3 triggerkiln.py lint examples/good-skill     # exit 0
python3 triggerkiln.py init my-new-skill
python3 triggerkiln.py lint path/to/skill --strict
python3 triggerkiln.py lint path/to/skill --format json
python3 triggerkiln.py test path/to/skill
```

不想 clone？每個
[release](https://github.com/nowpa/triggerkiln/releases) 附
zip 與 `.sha256` 校驗檔：

```bash
# 從 release 下載 triggerkiln-X.Y.Z.zip 與 .zip.sha256 後：
sha256sum -c triggerkiln-X.Y.Z.zip.sha256   # Linux
shasum -a 256 -c triggerkiln-X.Y.Z.zip.sha256   # macOS
# Windows PowerShell：Get-FileHash triggerkiln-X.Y.Z.zip -Algorithm SHA256
unzip triggerkiln-X.Y.Z.zip   # Windows：Expand-Archive triggerkiln-X.Y.Z.zip
cd triggerkiln-X.Y.Z
python3 triggerkiln.py lint examples/broken-skill
```

Release zip 另附 GitHub build-provenance attestation
（`gh attestation verify triggerkiln-X.Y.Z.zip --repo nowpa/triggerkiln`）。
Windows 上 `python3` 不在 PATH 時改用 `python` 或 `py`。

## 用法

```bash
python3 triggerkiln.py init my-new-skill            # 產生 ./my-new-skill/SKILL.md
python3 triggerkiln.py init my-new-skill --dir path/to/skills --description "Use when …"
python3 triggerkiln.py lint path/to/skill-folder    # 檢查 skill
python3 triggerkiln.py lint path/to/skill --strict  # warning 也失敗
python3 triggerkiln.py lint path/to/skill --format json
python3 triggerkiln.py test path/to/skill-folder    # 煙霧測試 scripts
python3 triggerkiln.py test path/to/skill --format json
python3 triggerkiln.py --version
```

`init` 只建立 `./<name>/SKILL.md`（或 `--dir` 之下），拒絕
覆寫既有 `SKILL.md`（加 `--force`；symlink/hardlink 目標即使
加 `--force` 也拒絕），並拒絕 agent 無法匹配的名稱（含
Windows 保留名）。產生的骨架 `lint` 無 error — 填完前恰有
6 個 TODO warning。`--description` 太短、是 placeholder 或缺
觸發語句時，產生當下就在 stderr 警告。

Exit code：

| Code | 意義 |
|---|---|
| 0 | 乾淨，或只有 warning（`lint` 未加 `--strict`） |
| 1 | 有 error；`--strict` 下有 warning；`test` 失敗（含缺 `SKILL.md`） |
| 2 | 用法/IO 錯誤：路徑錯誤、無效 `init` 名稱、骨架已存在且未加 `--force`、錯誤旗標 |

`--format json` 時 stdout 是一個 JSON 物件：
`{"schema_version": 1, "skill": <給定的路徑>, "errors": n,
"warnings": n, "findings": [{"severity", "check", "detail",
"line", "file"}, …]}` — `line` 為 1-based 或 `null`，`file`
是 finding 的 skill 相對來源。`test --format json` 另加
`"checked": n`（已編譯的 Python 檔數）；`test` 沒有
`--strict`（只有 `lint` 有）。IO 失敗維持同一 schema，單一
`io-error` finding。

## 檢查什麼

`lint` 檢查（完整 68 個 check id 與嚴重度表見英文
[README.md](README.md#check-ids)）：

- `SKILL.md` 為 UTF-8 且檔名恰為 `SKILL.md`（小寫
  `skill.md` 在 Windows/macOS 可用、Linux CI 會被拒，給改名
  提示而非靜默通過）。
- frontmatter 存在且閉合，`name` 有效（ASCII 小寫字母/數字
  以單一連字號分隔，≤64 字元，與資料夾名不一致為 warning）。
- `description` 存在且說明*何時*使用 — 那就是觸發器。長度以
  `description` + `when_to_use` 合計：低於 40 個有效字元
  （CJK 計三倍；emoji、零寬與標點填充不計）警告，超過
  1024 字元警告。
- 每個相對連結（inline、reference-style、raw HTML）與
  `#fragment` 錨點都指向存在的目標；body 提到的
  `scripts/…` / `references/…` 等路徑真的在資料夾內且不逃出
  資料夾。body 行尾加 `triggerkiln:ignore` 可豁免該行的 body
  檢查（不影響 frontmatter 與整體檢查；密鑰與 bidi 檢查永不
  豁免）。
- 無殘留 placeholder（`TODO:`、`TBD.`、lorem ipsum、
  `[insert … here]`、待補/待填等；教 TODO 處理的完成 skill
  把範例放 backtick 或 fence 即可保持乾淨）。
- 至少一個可複製的程式範例、非空 body、body ≤500 行。
- frontmatter 型別錯誤（`license: 123`、`model: [opus]`、
  重複 key、tab 分隔、未定義 alias 等）是 finding，不是靜默
  通過。
- 疑似密鑰形狀（GitHub/AWS/API 與支付金鑰、私鑰區塊、憑證
  賦值、帶 token 的 URL）掃描每個交付文字檔；危險指令
  （下載後執行、pipe-to-shell、根目錄刪除）掃描 fence、
  inline code、guide 與附帶 script；過寬授權（裸
  `Bash`/`Write`、`Read(**)`、`mcp__*`）與附帶 auto-exec
  設定（Makefile、`.vscode/tasks.json`、hooks 目錄等）警告。

`test` 在記憶體中編譯每個附帶 `.py`/`.pyw`（不寫入 skill
資料夾），並交叉檢查 body 引用的檔案存在且非空、frontmatter
有效 — `checked 0` 又跑缺失 script 是失敗，不是通過。

`lint` 與 `test` 接受 skill 資料夾、資料夾內的 `.`，或
`SKILL.md` 檔本身。

## 當 agent skill 用

`skills/trigger-kiln/` 是現成、自包含的 skill（附帶
`scripts/triggerkiln.py`，由測試保持 byte-identical）：把該
資料夾複製到 agent 的 skills 目錄，它就會在宣稱完成前檢查
自己建立或修改的 skill。它 dogfood 乾淨 —
`python3 triggerkiln.py lint skills/trigger-kiln` 無 finding。

## 已知限制

摘要（完整版見英文 [README.md](README.md#known-limits)）：
frontmatter 解析是刻意精簡的 YAML 子集；觸發品質檢查是
啟發式（長度、「use when」語句），抓得到空 description，抓
不到微妙錯誤；`test` 只編譯不執行，非 Python script 不做
語法檢查；單行超過 20,000 字元跳過連結/引用檢查並警告
（`line-too-long`），危險指令掃描每行上限前 20,000 字元，
避免病態輸入掛住 linter；密鑰掃描只認高信心形狀，不是通用
密鑰掃描器；一次一個 skill 資料夾，整個 repo 請在 CI 迴圈。
它不是 spec 符合性驗證器 — 嚴格
[agentskills.io](https://agentskills.io/specification) 符合性
請另跑官方 skills-ref 驗證器。

## 在 CI 使用

GitHub Action（composite，尚未上 Marketplace — 以 tag 或 SHA
固定；下方 v0.2.6 pin 要等該 tag 發布才解析，在此之前用
v0.2.5）：

```yaml
- uses: nowpa/triggerkiln@v0.2.6
  with:
    path: skills/my-skill
    strict: "true"
    # python-executable: python3   # 預設
# outputs: errors, warnings, exit-code
```

pre-commit（`.pre-commit-config.yaml`）：

```yaml
- repo: https://github.com/nowpa/triggerkiln
  rev: v0.2.6
  hooks:
    - id: triggerkiln
      args: [skills/my-skill]
```

## 開發

```bash
python3 -m unittest discover -s tests   # 105 tests
```

## 授權

MIT — 見 [LICENSE](LICENSE)。貢獻：
[CONTRIBUTING.md](CONTRIBUTING.md)；安全：
[SECURITY.md](SECURITY.md)；支援：[SUPPORT.md](SUPPORT.md)；
行為準則：[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)；變更：
[CHANGELOG.md](CHANGELOG.md)；[English](README.md)；無障礙：
[ACCESSIBILITY.md](ACCESSIBILITY.md)；引用本專案請用
[CITATION.cff](CITATION.cff)（範圍僅限 TriggerKiln 本身，
不含被檢查的 skill）。
