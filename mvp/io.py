from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from copy import deepcopy
from pathlib import Path
from typing import Any


_REPLACE_LOCK = threading.Lock()


def read_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as stream:
        content = stream.read()
    # Release the Windows file handle before parsing potentially large JSON.
    return json.loads(content)


def _replace_with_retry(source: Path, destination: Path) -> None:
    """Retry transient sharing/access violations without weakening atomicity.

    Readers in other processes and antivirus/indexers do not share our lock.
    Real permission errors still propagate after the bounded retry budget.
    """
    for attempt in range(7):
        try:
            with _REPLACE_LOCK:
                os.replace(source, destination)
            return
        except OSError as exc:
            transient = isinstance(exc, PermissionError) or getattr(exc, "winerror", None) in {5, 32, 33}
            if not transient or attempt == 6:
                raise
            # Sleep outside the lock so unrelated writes can continue.
            time.sleep(min(.01 * 2 ** attempt, .16))


def with_text_input(raw: dict[str, Any], path: Path) -> dict[str, Any]:
    document = read_json(path)
    if not isinstance(document, dict) or document.get("roundId") != raw["roundId"]:
        raise ValueError("text input roundId must match the trajectory roundId")
    if not isinstance(document.get("texts"), list):
        raise ValueError("text input requires a texts list")
    result = deepcopy(raw)
    result["texts"] = document["texts"]
    result["textToleranceSeconds"] = document.get("toleranceSeconds", 120)
    return result


def write_json(path: Path, value: Any) -> None:
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def write_text(path: Path, value: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        # A unique sibling file keeps concurrent writers from sharing a staging file.
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                         dir=path.parent, prefix=path.name + ".", suffix=".tmp",
                                         delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        # Windows may reject simultaneous replacements of the same destination.
        _replace_with_retry(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

