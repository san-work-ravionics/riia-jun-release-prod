"""File store for the stop-loss feature (ADR-002): ``<model.path>/<INST>/stoploss/`` and the
ASTA signal model's split sidecar ``<model>.split.json``.  Built from a directory (no session)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

import joblib

from rita.config import get_settings


class StopLossArtifactRepository:
    def __init__(self, model_dir: Path) -> None:
        self._model_dir = Path(model_dir)

    @classmethod
    def from_settings(cls) -> "StopLossArtifactRepository":
        return cls(Path(get_settings().model.path))

    def _dir(self, instrument: str) -> Path:
        return self._model_dir / instrument.upper() / "stoploss"

    @staticmethod
    def _atomic(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text)
        os.replace(tmp, path)

    def read(self, instrument: str, name: str) -> dict | None:
        path = self._dir(instrument) / f"{name}.json"
        if not path.is_file():
            return None
        return json.loads(path.read_text())

    def write(self, instrument: str, name: str, payload: dict) -> None:
        self._atomic(self._dir(instrument) / f"{name}.json", json.dumps(payload, default=str, indent=1))

    def remove(self, instrument: str, name: str) -> None:
        (self._dir(instrument) / f"{name}.json").unlink(missing_ok=True)

    def save_model(self, instrument: str, bundle: dict) -> None:
        path = self._dir(instrument) / "model.joblib"
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        joblib.dump(bundle, tmp)
        os.replace(tmp, path)

    def load_model(self, instrument: str) -> dict | None:
        path = self._dir(instrument) / "model.joblib"
        return joblib.load(path) if path.is_file() else None

    # ── ASTA signal model ──────────────────────────────────────────────────────

    def write_split_sidecar(self, model_path: str, meta: dict[str, Any]) -> None:
        path = Path(model_path)
        meta = {**meta, "model_sha": hashlib.sha256(path.read_bytes()).hexdigest()}
        self._atomic(path.with_suffix(".split.json"), json.dumps(meta, default=str, indent=1))

    def signal_model(self, instrument: str, split: dict[str, str]) -> tuple[Path, dict] | None:
        """Newest ASTA zip whose sidecar says causal labels and exactly this data split."""
        folder = self._model_dir / instrument.upper()
        pattern = f"rita_ddqn_asta_{instrument.lower()}_*.split.json"
        for side in sorted(folder.glob(pattern), key=lambda p: p.stat().st_mtime, reverse=True):
            model = side.with_name(side.name.replace(".split.json", ".zip"))
            if not model.is_file():
                continue
            meta = json.loads(side.read_text())
            if (meta.get("causal") and all(str(meta.get(k)) == v for k, v in split.items())
                    and meta.get("model_sha") == hashlib.sha256(model.read_bytes()).hexdigest()):
                return model, meta
        return None
