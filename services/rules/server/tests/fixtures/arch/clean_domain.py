from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
import json


@dataclass(frozen=True)
class Stamp:
    at: datetime

    def dump(self) -> str:
        return json.dumps({"at": self.at.isoformat()})

