"""What visitors said, what the agent answered and which tools it used, one JSON object per
line in logs/conversations-YYYY-MM-DD.jsonl on the robot (kept 14 days). The screen sends
the entries; nothing leaves the robot. Read it to see how a conversation went wrong.
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime, timedelta
from pathlib import Path

log = logging.getLogger(__name__)
KEEP_DAYS = 14
MAX_TEXT = 4000
KINDS = {"start", "end", "user", "agent", "tool", "tool_result", "event"}


class ConversationLog:
    def __init__(self, folder: Path):
        self.folder = folder
        self._pruned_on: date | None = None

    def write(self, message: dict) -> None:
        kind = message.get("kind")
        if kind not in KINDS:
            return
        entry = {"t": datetime.now().isoformat(timespec="seconds"), "kind": kind}
        for key in ("session", "text", "name", "args", "model", "ms", "error"):
            value = message.get(key)
            if value is None:
                continue
            if isinstance(value, str):
                value = value[:MAX_TEXT]
            elif len(json.dumps(value, ensure_ascii=False)) > MAX_TEXT:
                value = json.dumps(value, ensure_ascii=False)[:MAX_TEXT]
            entry[key] = value
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            today = date.today()
            with open(self.folder / f"conversations-{today.isoformat()}.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
            if self._pruned_on != today:
                self._pruned_on = today
                self._prune(today)
        except OSError as err:  # a full disk must not take the robot down
            log.warning("conversation log: %s", err)

    def _prune(self, today: date) -> None:
        oldest = (today - timedelta(days=KEEP_DAYS)).isoformat()
        for path in self.folder.glob("conversations-*.jsonl"):
            if path.stem.removeprefix("conversations-") < oldest:
                path.unlink(missing_ok=True)

