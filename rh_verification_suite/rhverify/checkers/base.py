from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict

from ..config import CheckerConfig, SuiteConfig


@dataclass(frozen=True)
class CheckerContext:
    cfg: SuiteConfig
    work_dir: Path
    export_file: Path
    constants_file: Path


class Checker:
    def __init__(self, config: CheckerConfig):
        self.config = config

    def run(self, context: CheckerContext) -> Dict[str, Any]:
        raise NotImplementedError
