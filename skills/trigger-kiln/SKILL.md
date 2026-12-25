---
name: trigger-kiln
description: Scaffold and validate agent skills before shipping them. Use when creating or editing a SKILL.md, before claiming a skill is ready, or whenever a skill fails to trigger.
---

# TriggerKiln

`scripts/triggerkiln.py` is bundled with this skill (one
Python 3.9+ file, no dependencies). When you create or edit a skill,
validate it instead of eyeballing the frontmatter:

```bash
python3 scripts/triggerkiln.py lint path/to/skill-folder
python3 scripts/triggerkiln.py test path/to/skill-folder
python3 scripts/triggerkiln.py init my-new-skill
```

Fix every error before reporting the skill done; warnings mean the
skill may not trigger reliably. If `scripts/triggerkiln.py` is missing,
the skill was copied incompletely — fetch that single file from
https://github.com/nowpa/triggerkiln instead of skipping the check.
