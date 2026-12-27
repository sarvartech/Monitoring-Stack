import logging
import os
import re
from pathlib import Path
from typing import List, Optional, Tuple
import yaml

from config import settings

logger = logging.getLogger("GroupClassifier")


class GroupClassifier:
    """
    White-label project/group classifier.
    Resolution order:
      1. Explicit Prometheus `project` label (if non-empty and not 'GENERAL')
      2. Regex pattern rules from `config/groups.yml`
      3. `default_group` from YAML (or 'INFRASTRUCTURE')
    """

    def __init__(self) -> None:
        self._default_group: str = "INFRASTRUCTURE"
        self._compiled_rules: List[Tuple[str, List[re.Pattern]]] = []
        self._mtime: float = 0.0
        self._config_path = self._resolve_path()
        self._load_if_changed()

    def _resolve_path(self) -> Path:
        candidates = [
            Path(settings.GROUPS_CONFIG_PATH),
            Path(__file__).resolve().parent.parent / "config" / "groups.yml",
            Path.cwd() / "config" / "groups.yml",
        ]
        for p in candidates:
            if p.is_file():
                return p
        return Path(settings.GROUPS_CONFIG_PATH)

    def _load_if_changed(self) -> None:
        if not self._config_path.is_file():
            return
        try:
            mtime = os.path.getmtime(self._config_path)
            if mtime == self._mtime:
                return
            with open(self._config_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f) or {}

            self._default_group = str(data.get("default_group") or "INFRASTRUCTURE")
            compiled: List[Tuple[str, List[re.Pattern]]] = []
            for entry in data.get("rules", []):
                grp = str(entry.get("group", "")).strip()
                pats = []
                for p in entry.get("patterns", []):
                    try:
                        pats.append(re.compile(str(p), re.IGNORECASE))
                    except re.error as exc:
                        logger.warning(f"Invalid regex '{p}' in groups.yml: {exc}")
                if grp and pats:
                    compiled.append((grp, pats))

            self._compiled_rules = compiled
            self._mtime = mtime
            logger.info(f"Loaded {len(compiled)} group classification rules from {self._config_path}")
        except Exception as exc:
            logger.error(f"Failed to load {self._config_path}: {exc}")

    def classify(self, host_name: str, prometheus_project: Optional[str] = None) -> str:
        if prometheus_project and prometheus_project.strip() and prometheus_project.strip().upper() != "GENERAL":
            return prometheus_project.strip()

        self._load_if_changed()
        if not host_name:
            return self._default_group

        for group_name, patterns in self._compiled_rules:
            for pattern in patterns:
                if pattern.search(host_name):
                    return group_name

        return prometheus_project.strip() if prometheus_project and prometheus_project.strip() else self._default_group


group_classifier = GroupClassifier()
