from datetime import date, timedelta
from urllib.parse import urlencode

from django.utils import timezone

PRESETS = [
    ("today", "Today"),
    ("7", "Last 7 days"),
    ("15", "Last 15 days"),
    ("30", "Last 30 days"),
    ("month", "This month"),
    ("all", "All time"),
]
LABELS = dict(PRESETS)


def _parse(value):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


class Period:
    """A date range chosen with the filter bar (preset buttons or custom from/to)."""

    def __init__(self, request, default="30"):
        today = timezone.localdate()
        g = request.GET
        start, end = _parse(g.get("from")), _parse(g.get("to"))
        preset = g.get("period") or default
        if start or end:
            preset = "custom"
            end = end or today
            if start and end < start:
                start, end = end, start
        elif preset == "today":
            start = end = today
        elif preset in ("7", "15", "30"):
            start, end = today - timedelta(days=int(preset) - 1), today
        elif preset == "month":
            start, end = today.replace(day=1), today
        else:
            preset, start, end = "all", None, None
        self.preset, self.start, self.end = preset, start, end
        self.extra = [(k, v) for k in g for v in g.getlist(k) if k not in ("period", "from", "to", "page") and v]

    @property
    def label(self):
        if self.preset == "custom":
            return f"{self.start:%d %b %Y} to {self.end:%d %b %Y}" if self.start else f"Up to {self.end:%d %b %Y}"
        return LABELS[self.preset]

    @property
    def presets(self):
        out = []
        for key, label in PRESETS:
            q = urlencode(self.extra + [("period", key)])
            out.append({"key": key, "label": label, "url": "?" + q, "active": key == self.preset})
        return out

    def filter(self, qs, field="date"):
        if self.start:
            qs = qs.filter(**{f"{field}__gte": self.start})
        if self.end:
            qs = qs.filter(**{f"{field}__lte": self.end})
        return qs
