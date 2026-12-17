"""Public result for a history bounds observation."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .constants import TIME_TYPE


@dataclass(frozen=True)
class HistoryBounds:
    status: str
    first_available_time: np.datetime64 | None = None
    last_available_time: np.datetime64 | None = None

    def __post_init__(self):
        first, last = self.first_available_time, self.last_available_time
        if self.status == 'known':
            if any(not isinstance(t, np.datetime64) or t.dtype != TIME_TYPE or np.isnat(t)
                   for t in (first, last)) or first > last:
                raise ValueError('known history bounds require two ordered LTI timestamps')
        elif self.status == 'partial':
            label = first if last is None else last
            if ((first is not None and last is not None) or not isinstance(label, np.datetime64)
                    or label.dtype != TIME_TYPE or np.isnat(label)):
                raise ValueError('partial history bounds require exactly one LTI timestamp')
        elif self.status not in ('unknown', 'empty') or first is not None or last is not None:
            raise ValueError('unknown or empty history bounds require two None values')
