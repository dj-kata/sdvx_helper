"""Local, operation-scoped interval evidence for horizontal source echoes."""
from tools.select_collection_capture import RowEvidence, _pinned_text_position
from tools.select_collection_marquee import _ink_support, _mask, loop_witness, translation
from tools.select_collection_start import _complete, _position_shift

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


def strict_interval(a, b, dx):
    """Use the already measured displacement; demand strict full overlap."""
    if dx is None or dx < 0 or a.shape != b.shape:
        return False
    if dx:
        return _pinned_text_position(a[:, dx:], b[:, :-dx])
    return _pinned_text_position(a, b)


def reset_pane_support(saved, source, arrival, echoes):
    """Corroborate the *visible* reset pane using independent actual crops.

    A candidate wrap is not a period-based match. The saved crop must
    overlap the new crop strictly, and the actual source head must cover
    every newly exposed glyph, including a broad overlap across the seam.
    Each actual source echo's newly exposed columns must also agree.
    No synthesized crop is returned, and no transition link is minted.
    """
    if not all(_mask(x) and _ink_support(x) and x.shape == arrival.shape
               for x in (saved, source, arrival)):
        return False
    if (_complete(arrival) and _pinned_text_position(saved, arrival)
            and _pinned_text_position(source, arrival)):
        return all(dx == 0 and _pinned_text_position(mask, arrival)
                   for mask, dx in echoes)
    shift = translation(saved, arrival)
    if shift is None or shift >= 0:
        return False
    missing = -shift
    if not _pinned_text_position(saved[:, :-missing], arrival[:, missing:]):
        return False
    wrap = loop_witness(arrival, source)
    if wrap is None:
        return False
    start, width = wrap.head.start, wrap.head.width
    end = start + width
    if (start > missing or end < missing + 64
            or (arrival[:, :start] > 20).any()
            or not _pinned_text_position(arrival[:, start:end],
                                         source[:, wrap.gap_end:wrap.gap_end+width])):
        return False
    # The head/overlap checks cover the entire destination. For every
    # preceding source echo, verify the newly exposed suffix in that same
    # head coordinate system, using measured travel, never a guessed period.
    first_new = source.shape[1] - wrap.gap_end + start
    for mask, dx in echoes:
        if dx < 0 or first_new + dx > arrival.shape[1]:
            return False
        if dx and not _pinned_text_position(mask[:, -dx:],
                                            arrival[:, first_new:first_new+dx]):
            return False
    return True


class HorizontalIntervals:
    """Never changes the origin, deadline, saved crops or destination timer.

    Each step compares every pane to its *previous actual* fresh observation.
    Only one operation owns this object.  An absent/bad frame is irreversible
    loss for the chained path, even when later frames appear to match.
    """

    def __init__(self, source, sequence, at):
        self.source = self.previous = source
        self.source_token = self.token = sequence, at
        self.echoes = 0
        self.rows = tuple(n for n in ROWS if getattr(source, n) is not None)
        self.directions = dict.fromkeys(NAMES, 0)
        self.failure = None
        self.latest = None
        self.failure_interval = None
        # Separate negative evidence from mere inability to build a chain:
        # e.g. a missing frame or an unavailable optional neighboring row.
        self.echo_conflict = None
        # Independent *negative-only* sampling history. Losing a positive
        # interval never resurrects it, but two subsequent readable echoes
        # can still demonstrate a reverse movement.
        self.echo_previous = None
        self.echo_token = None
        self.chained = False
        # Stronger, separate observation history solely for direct-path
        # quality refinement. Failure of the ordinary destination interval
        # does not revive this chain or permit a horizontal link.
        self.reset_echoes = []
        self.reset_travel = dict.fromkeys(NAMES, 0)
        self.reset_echo_valid = True

    def invalidate_reset(self):
        self.reset_echo_valid = False

    def _retain_reset_echo(self, point, sequence, at, panes):
        if not self.reset_echo_valid:
            return
        if (len(self.reset_echoes) >= 32 or sequence <= self.token[0]
                or not 0 < at-self.token[1] <= .35
                or self.echo_conflict is not None or self.failure is not None
                or self.rows != ROWS or not self.source.sig.nontext_matches(point.sig)
                or not all(strict_interval(a,b,panes[name]["dx"])
                           for name,a,b in zip(NAMES,self.previous.sig.titles,
                                                point.sig.titles,strict=True))):
            self.invalidate_reset()
            return
        for name in NAMES:
            self.reset_travel[name] += panes[name]["dx"]
        self.reset_echoes.append((point, dict(self.reset_travel)))

    def reset_support(self, endpoint, first, sequence, at):
        if (not self.reset_echo_valid or not self.reset_echoes
                or self.failure is not None or self.echo_conflict is not None
                or self.rows != ROWS or sequence <= self.token[0]
                or not 0 < at-self.token[1] <= .35):
            return False
        # Each role supplies its own evidence. A still, complete artist is
        # independent corroboration, not a substitute for either title.
        a,b,c = (p.sig.titles[1] for p in (endpoint,self.source,first))
        if (not _complete(c) or not _pinned_text_position(a,c)
                or not _pinned_text_position(b,c)):
            return False
        if any(travel["artist"] or not _pinned_text_position(p.sig.titles[1],c)
               for p,travel in self.reset_echoes):
            return False
        if not any(self.reset_travel[n] > 0 for n in ("left_title","right_title")):
            return False
        return all(reset_pane_support(endpoint.sig.titles[i], self.source.sig.titles[i],
                                     first.sig.titles[i],
                                     [(p.sig.titles[i],travel[NAMES[i]])
                                      for p,travel in self.reset_echoes])
                   for i in (0,2))


    def break_echo_history(self):
        self.echo_previous = None
        self.echo_token = None

    def _readable_source(self, point):
        return (point.geometry == self.source.geometry
                and point.slot == self.source.slot
                and point.levels == self.source.levels
                and self._complete_levels(point.levels))

    def _remember_source_echo(self, point, sequence, at):
        if self._readable_source(point):
            self.echo_previous = point
            self.echo_token = sequence, at
        else:
            self.break_echo_history()

    def lose(self, sequence, at, reason):
        self.break_echo_history()
        self.invalidate_reset()
        if self.failure is None:
            self.failure = reason
        self.latest = dict(source_sequence=self.token[0], source_at=self.token[1],
                           destination_sequence=sequence, destination_at=at,
                           failure=self.failure)
        if self.failure_interval is None:
            self.failure_interval = self.latest

    @staticmethod
    def _complete_levels(levels):
        # Detector's song classification accepts exactly three recognized
        # levels and either a recognized fourth level or a corroborated
        # blank fourth cell. Missing required levels are not differences.
        def known(value):
            return type(value) is int and 1 <= value <= 20

        return (len(levels) == 4 and all(known(v) for v in levels[:3])
                and (levels[3] is None or known(levels[3])))

    def _check_structural_echo(self, point, sequence, at, rows,
                               *, segment_rows=None):
        # Only song observations of the original semantic slot and geometry
        # reach this helper. A compare failure or unobserved neighbor is not
        # a contradiction. The source rows were retained at the actual send
        # boundary; a segment row is authoritative only if that same row
        # survived the entire previously positive chain.
        if (self.echo_conflict is not None or point.geometry != self.source.geometry
                or point.slot != self.source.slot):
            return
        conflicts = {}
        for name in ROWS:
            if rows[name] == "contradiction":
                reference, token = self.source, self.source_token
            elif (segment_rows is not None and name in self.rows
                  and segment_rows[name] == "contradiction"):
                reference, token = self.previous, self.token
            else:
                continue
            old, current = getattr(reference, name), getattr(point, name)
            details = {}
            if isinstance(old, RowEvidence) and isinstance(current, RowEvidence):
                old.compare_row(current, details=details)
            conflicts[name] = dict(reference_sequence=token[0], reference_at=token[1],
                                   result="contradiction", **details)

        levels = []
        if (self._complete_levels(self.source.levels)
                and self._complete_levels(point.levels)):
            levels = [dict(slot=i, source=a, observed=b)
                      for i, (a, b) in enumerate(zip(self.source.levels, point.levels, strict=True))
                      if a != b]
        if not conflicts and not levels:
            return
        failure = ("neighbor_contradiction" if conflicts else "levels_contradiction")
        self.echo_conflict = dict(source_sequence=self.source_token[0],
                                  source_at=self.source_token[1],
                                  destination_sequence=sequence, destination_at=at,
                                  slot=point.slot, failure=failure,
                                  row_conflicts=conflicts,
                                  level_changes=levels)

    def _check_readable_echo(self, point, sequence, at, panes, token, *, reverse_only=False):
        # Separate the quality of the negative text evidence from the
        # positive chain's full non-text equality requirement. A recognized
        # old slot with unchanged geometry and semantic level list can
        # expose reverse motion even while its artwork is being illuminated.
        if (self.echo_conflict is not None
                or point.geometry != self.source.geometry
                or point.slot != self.source.slot
                or point.levels != self.source.levels):
            return
        nontext_match = bool(self.source.sig.nontext_matches(point.sig))
        for name, result in panes.items():
            dx = result["dx"]
            reverse = dx is not None and dx < 0
            unresolved = result["status"] in ("ambiguous", "unverified")
            if not reverse and (reverse_only or not unresolved):
                continue
            # Unique reverse translation already proves broad prior-content
            # overlap in this pane. A readable but unmatched/ambiguous pane
            # instead needs independent support for the source selection:
            # retain R76's full non-text path, or two other positive panes.
            # An unobservable pane supplies neither positive nor negative
            # text evidence, regardless of the jacket.
            corroborating = [other for other, evidence in panes.items()
                             if other != name and evidence["dx"] is not None
                             and evidence["dx"] >= 0]
            if reverse:
                basis = "unique_reverse"
                failure = "reverse_movement"
            elif nontext_match:
                basis = "readable_with_nontext_match"
                failure = result["status"]
            elif len(corroborating) == len(NAMES)-1:
                basis = "readable_with_other_panes"
                failure = result["status"]
            else:
                continue
            self.echo_conflict = dict(source_sequence=token[0], source_at=token[1],
                                      destination_sequence=sequence, destination_at=at,
                                      pane=name, failure=name + ":" + failure,
                                      comparison=("pre_key" if token == self.source_token
                                                  else "previous_source_echo"),
                                      panes=panes, nontext_match=nontext_match,
                                      corroborating_panes=corroborating, basis=basis)
            return

    def observe_echo_veto(self, point, sequence, at, compare_row, *, structural_only=False):
        # Even outside the link window, a readable source echo can expose
        # negative evidence. Never advance the chain, its timestamp, or the
        # arrival deadline using this observation.
        if self.echo_conflict is None:
            rows = {name: compare_row(getattr(self.source, name), getattr(point, name))
                    for name in ROWS}
            self._check_structural_echo(point, sequence, at, rows)
            if self.echo_conflict is None and not structural_only:
                if self._readable_source(point):
                    # A consecutive actual observation provides negative
                    # evidence even when the positive lineage was lost.
                    # Do not combine across missing/other-slot frames,
                    # stale acquisition gaps, repeated or reversed tokens.
                    previous, token = self.echo_previous, self.echo_token
                    if (previous is not None and token is not None
                            and sequence > token[0] and 0 < at-token[1] <= .35):
                        # After chain loss the adjacent sample cannot
                        # supply R76's broad unreadable/unmatched veto.
                        # Only a uniquely measured reverse is new evidence.
                        self._check_readable_echo(point, sequence, at,
                                                  compare_interval(previous.sig, point.sig),
                                                  token, reverse_only=True)
                # Keep the established direct pre-key veto independent of
                # the adjacent comparison and its extra eligibility tests.
                # Neither comparison can create a link.
                if self.echo_conflict is None:
                    self._check_readable_echo(point, sequence, at,
                                              compare_interval(self.source.sig, point.sig),
                                              self.source_token)
                self._remember_source_echo(point, sequence, at)

    def observe(self, point, sequence, at, compare_row, *, destination):
        if destination:
            self.break_echo_history()
        if self.failure:
            self.invalidate_reset()
            if not destination and self.echo_conflict is None:
                # The failed positive interval is never reopened. Preserve
                # direct and adjacent negative checks independently.
                self.observe_echo_veto(point, sequence, at, compare_row)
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
        if not destination:
            self._check_structural_echo(point, sequence, at, rows,
                                        segment_rows=segment_rows)
        self.rows = tuple(n for n in self.rows if rows[n] == segment_rows[n] == "match")
        panes = compare_interval(previous.sig, point.sig)
        if not destination:
            self._check_readable_echo(point, sequence, at, panes, self.token)
            self._remember_source_echo(point, sequence, at)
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
        if not destination:
            self._retain_reset_echo(point,sequence,at,panes)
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
                    failure_interval=self.failure_interval, echo_conflict=self.echo_conflict,
                    echo_previous=(dict(sequence=self.echo_token[0], at=self.echo_token[1])
                                   if self.echo_token is not None else None))
