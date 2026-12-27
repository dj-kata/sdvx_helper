"""Local, operation-scoped interval evidence for horizontal source echoes."""
from tools.select_collection_capture import _pinned_text_position
from tools.select_collection_marquee import _ink_support, _mask, translation
from tools.select_collection_start import _position_shift

NAMES = ("left_title", "artist", "right_title")
ROWS = ("adjacent_above", "adjacent_below")


def compare_interval(a, b):
    out = {}
    for name, x, y in zip(NAMES, a.titles, b.titles, strict=True):
        if (not _mask(x) or not _mask(y) or x.shape != y.shape
                or not _ink_support(x) or not _ink_support(y)):
            status, dx = "unobservable", None
        elif _pinned_text_position(x, y):
            status, dx = "same_position", 0
        else:
            dx = translation(x, y)
            status = ("unique_movement" if dx is not None else
                      "ambiguous" if _position_shift(x, y) == "ambiguous" else
                      "unverified")
        out[name] = dict(status=status, dx=dx)
    return out


class HorizontalIntervals:
    """Never changes the origin, deadline, saved crops or destination timer.

    Each step compares every pane to its *previous actual* fresh observation.
    Only one operation owns this object.  An absent/bad frame is irreversible
    loss for the chained path, even when later frames appear to match.
    """

    def __init__(self, source, sequence, at):
        self.source = self.previous = source
        self.token = sequence, at
        self.echoes = 0
        self.rows = tuple(n for n in ROWS if getattr(source, n) is not None)
        self.directions = dict.fromkeys(NAMES, 0)
        self.failure = None
        self.latest = None
        self.failure_interval = None
        self.chained = False

    def lose(self, sequence, at, reason):
        if self.failure is None:
            self.failure = reason
        self.latest = dict(source_sequence=self.token[0], source_at=self.token[1],
                           destination_sequence=sequence, destination_at=at,
                           failure=self.failure)
        if self.failure_interval is None:
            self.failure_interval = self.latest

    def observe(self, point, sequence, at, compare_row, *, destination):
        if self.failure:
            # Preserve the first loss and do not compare across a missing
            # or rejected frame. The current sample did not restore lineage.
            self.latest = dict(destination_sequence=sequence, destination_at=at,
                               failure=self.failure, status="not_compared_after_loss")
            return False
        previous = self.previous
        source = self.source
        rows = {name: compare_row(getattr(source, name), getattr(point, name))
                for name in ROWS}
        segment_rows = {name: compare_row(getattr(previous, name), getattr(point, name))
                        for name in ROWS}
        self.rows = tuple(n for n in self.rows if rows[n] == segment_rows[n] == "match")
        panes = compare_interval(previous.sig, point.sig)
        reason = None
        if (point.geometry != source.geometry or point.levels != source.levels):
            reason = "geometry_or_levels_changed"
        elif not destination and not source.sig.nontext_matches(point.sig):
            reason = "echo_nontext_changed"
        elif "contradiction" in (*rows.values(), *segment_rows.values()):
            reason = "neighbor_contradiction"
        elif not self.rows:
            reason = "retained_neighbor_lost"
        for name, result in panes.items():
            dx = result["dx"]
            if dx is None:
                reason = reason or name + ":" + result["status"]
            elif dx:
                direction = 1 if dx > 0 else -1
                if self.directions[name] not in (0, direction) or direction < 0:
                    reason = reason or name + ":reverse_movement"
                self.directions[name] = direction
        if reason:
            self.failure = reason
        self.latest = dict(source_sequence=self.token[0], source_at=self.token[1],
                           destination_sequence=sequence, destination_at=at,
                           panes=panes, source_rows=rows, interval_rows=segment_rows,
                           retained_rows=list(self.rows), failure=self.failure)
        if self.failure and self.failure_interval is None:
            self.failure_interval = self.latest
        self.previous = point
        self.token = sequence, at
        if not destination:
            self.echoes += 1
        return not self.failure

    def diagnostic(self):
        return dict(echoes=self.echoes, failure=self.failure,
                    chained=self.chained, interval=self.latest,
                    failure_interval=self.failure_interval)
