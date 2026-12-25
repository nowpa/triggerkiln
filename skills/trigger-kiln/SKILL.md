---
name: trigger-kiln
description: Scaffold and validate agent skills before shipping them. Use when creating or editing a SKILL.md, before claiming a skill is ready, or whenever a skill fails to trigger.
---

# TriggerKiln

`scripts/triggerkiln.py` is bundled with this skill (one
Python 3.9+ file, no dependencies). When you create or edit a skill,
validate it instead of eyeballing the frontmatter. Run these from
this skill's root folder (the folder containing this `SKILL.md`) —
or replace `scripts/` with `$CLAUDE_SKILL_DIR/scripts/` when your
working directory is the project being checked, so the script is
found and `init` creates the new skill where you intend:

```bash
python3 scripts/triggerkiln.py lint path/to/skill-folder
python3 scripts/triggerkiln.py test path/to/skill-folder
python3 scripts/triggerkiln.py init my-new-skill
```

Fix every error before reporting the skill done; warnings mean the
skill may not trigger reliably. If `scripts/triggerkiln.py` is missing,
the skill was copied incompletely — fetch that single file from
[the repository copy](https://github.com/nowpa/triggerkiln/blob/v0.2.6/skills/trigger-kiln/scripts/triggerkiln.py)
([raw file](https://raw.githubusercontent.com/nowpa/triggerkiln/v0.2.6/skills/trigger-kiln/scripts/triggerkiln.py))
instead of skipping the check. (Those v0.2.6 links
resolve only once that tag is published; use the
v0.2.5 tag in the same URLs until then.)
