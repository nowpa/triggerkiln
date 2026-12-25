---
name: good-skill
description: Check a CSV file for totals that do not add up before reporting numbers from it. Use when the user shares a spreadsheet or asks whether figures are right.
---

# Good Skill

Run the bundled checker instead of eyeballing the numbers:

```bash
python3 scripts/check.py data.csv
```

Report every error it prints; do not round or silently fix totals.

## Known limits

- CSV only; ask the user to export other formats first.
