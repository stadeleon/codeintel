import json
# ok: domain-world-io-py
import math
# ok: domain-world-io-py
from dataclasses import dataclass
# ok: domain-time-random-py
def later(now: float) -> float:
    return now + 1
# ok: domain-time-random-py
def at(clock) -> float:
    return clock.now()
# ok: domain-world-io-py
text = "open(...) and os.environ are only words here"
