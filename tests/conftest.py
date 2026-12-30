"""Isolated pytest environment setup applied BEFORE importing pc_brain modules."""

from __future__ import annotations

import os
import sys
import tempfile
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

_SESSION_TMP = tempfile.TemporaryDirectory(prefix="pcbrain_pytest_iso_")
_ROOT = Path(_SESSION_TMP.name)
(_ROOT / "brain").mkdir(parents=True, exist_ok=True)
(_ROOT / "sky").mkdir(parents=True, exist_ok=True)
(_ROOT / "tmp").mkdir(parents=True, exist_ok=True)

os.environ["PC_BRAIN_DATA_DIR"] = str(_ROOT / "brain")
os.environ["SKYDIVE_DATA_DIR"] = str(_ROOT / "sky")
os.environ["PC_BRAIN_MUTEX_NAME"] = f"Local\\PcBrainTestMutex_{uuid.uuid4().hex[:10]}"
os.environ["TEMP"] = str(_ROOT / "tmp")
os.environ["TMP"] = str(_ROOT / "tmp")
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.environ["PC_BRAIN_DISABLE_OVERLAY_BRIDGE"] = "1"
