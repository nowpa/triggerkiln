# TriggerKiln

**鍛造真的會被觸發的 agent skill。** Agent 只憑 `name` 與
`description` 決定是否載入 skill，再照 body 指向的檔案走。
TriggerKiln 產生新 skill 骨架，並檢查既有 skill 的靜默損壞：
無效名稱、太模糊不會觸發的 description、死連結、沒複製到的
script、殘留 TODO、疑似密鑰、危險指令、auto-exec 設定。

零相依 — Python 3.9+ 標準函式庫。無網路、無遙測，檔案不離開
你的機器。

```bash
git clone https://github.com/nowpa/triggerkiln.git
cd triggerkiln
python3 triggerkiln.py lint examples/broken-skill   # exit 1，3 errors / 4 warnings
python3 triggerkiln.py lint examples/good-skill     # exit 0
python3 triggerkiln.py init my-new-skill
python3 triggerkiln.py lint path/to/skill --strict
python3 triggerkiln.py lint path/to/skill --format json
python3 triggerkiln.py test path/to/skill
```

Exit code：0 乾淨（或只有 warning 且未加 `--strict`）、
1 有 error（或 `--strict` 下有 warning）、2 用法/IO 錯誤。
完整檢查清單（68 個 check id）、已知限制與競品比較見英文
[README.md](README.md)。
