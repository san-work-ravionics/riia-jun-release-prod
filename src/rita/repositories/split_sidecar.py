"""``<model>.split.json``: the data split a model was built with, saved beside its zip."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any


def write_split_sidecar(model_path: str, meta: dict[str, Any]) -> None:
    path = Path(model_path)
    meta = {**meta, "model_sha": hashlib.sha256(path.read_bytes()).hexdigest()}
    side = path.with_suffix(".split.json")
    tmp = side.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(meta, default=str, indent=1))
    os.replace(tmp, side)
