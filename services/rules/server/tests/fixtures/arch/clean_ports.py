from __future__ import annotations
from abc import ABC, abstractmethod
from datetime import datetime

from domain.catalogue import Catalogue


class Clock(ABC):
    @abstractmethod
    def now(self) -> datetime: ...

