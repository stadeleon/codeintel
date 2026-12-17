from __future__ import annotations
import json

from application.queries import summary
from ports.catalogue import Clock
from domain.catalogue import Catalogue
from adapters.driving.auth import guard

