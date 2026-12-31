"""Offline comparisons only. No acquisition, catalog, approval or input adapter.

Still images can measure distances, never establish arrival or settling.
Replay takes original Method E publication metadata, never a frame rate.
"""
import numpy as np
from PIL import Image

from src.select_ahash16 import pack, select_hash
from tools import select_collection_capture as cap
from tools import select_collection_e as e
from tools.select_propose_image import legacy_hash


def jacket_hashes(jacket):
    return int(legacy_hash(jacket), 16), select_hash(jacket)


def _thumb(image, row):
    y = 884 + 174 * row
    return image.crop((578, y, 724, y + 88))


def _hash16(thumb):
    return pack(thumb.convert('L').resize((16, 16), Image.Resampling.LANCZOS).tobytes())


def compare_rows(before, after):
    """Measure fixed ROIs even during scrolling. Only E judges registration."""
    if any(im.size != cap.SIZE or im.mode != 'RGB' for im in (before, after)):
        raise ValueError('expected upright RGB')
    move = e.down_row_assessment(before, after)
    pairs = {}
    for name, i, j in (('selected', 0, 0), ('above', 0, -1),
                       ('expected', 1, 0), ('below', 2, 1)):
        a, b = _thumb(before, i), _thumb(after, j)
        pairs[name] = dict(hamming=(_hash16(a) ^ _hash16(b)).bit_count(),
                           rgb_mae=cap.mae(cap.small(a, (24, 16)), cap.small(b, (24, 16))),
                           art=move['pairs'][name]['art_state'])
    return dict(outcome=move['outcome'], offset=move['offset'], pairs=pairs)


def horizontal_evidence(source, current, step):
    """Static screen consistency only. An unapproved variant always needs review."""
    if step not in (-1, 1):
        raise ValueError('one adjacent slot required')
    if source.kind != 'chart' or current.kind != 'chart' or source.geometry != current.geometry:
        return 'unverified'
    if source.levels != current.levels:
        return 'level_conflict'
    if current.slot != source.slot + step or current.badge['status'] != 'match':
        return 'destination_unverified'
    if not source.identity_ready or not current.identity_ready:
        return 'identity_unverified'
    if e._fixed_conflict(source.masks, current.masks):
        return 'manual_variant_review' if {source.slot, current.slot} == {2, 3} else 'text_conflict'
    if not all(cap.text_matches(a, b) for a, b in zip(source.masks, current.masks, strict=True)):
        return 'identity_unverified'
    return 'consistent'


def review_signal(frame):
    """Only relax edge strength/curvature. Probe fits skipped by the early gate."""
    if frame.kind != 'chart':
        return False
    if frame.quality_ready:
        return True
    checks = frame.quality['checks']
    if not all(checks[k] for k in ('contrast', 'edges', 'spread', 'no_grid', 'no_linear_expansion')):
        return False
    if checks['no_resampling_fit'] is not None:
        return checks['no_resampling_fit']
    art = np.asarray(frame.center, dtype=np.float32)
    profile = np.abs(np.diff(art, n=2, axis=0)).mean(axis=(1, 2))
    return e._resampling_fit(art, profile) is None


def _same_identity(a, b):
    return (a.levels == b.levels and a.slot == b.slot and a.geometry == b.geometry
            and all(cap.text_matches(x, y) for x, y in zip(a.masks, b.masks, strict=True))
            and not e._fixed_conflict(a.masks, b.masks)
            and not e._neighbor_conflict(a.rows, b.rows, e.ROWS))


def _coherent(a, b):
    return e._same_state(a, b) and _same_identity(a, b)


def compare_stream(detector, source, events, *, key, generation, sequence, at,
                   t_up=None, passive=False, passive_start=None, up='RIGHT', incomplete=False):
    """Replay one operation. Each event is (image, original observe kwargs).

    E remains the source of sticky stops, movement evidence and timing checks.
    The alternate window is for manual inspection only. A stable low-resolution
    image can still be wrong. Never export a save or continuation decision.
    """
    if generation is None or type(sequence) is not int or not e._finite_time(at):
        raise ValueError('missing source publication')
    if key not in ('LEFT', 'RIGHT', 'DOWN') or up not in ('LEFT', 'RIGHT') or (passive and key != 'DOWN'):
        raise ValueError('unsupported operation')
    ob = detector.observe(source)
    first = e.inspect_frame(detector, source, full_observation=ob)
    if (ob.kind != 'song' or first.kind != 'chart' or not first.identity_ready
            or first.badge['status'] != 'match'):
        raise ValueError('source unverified')
    baseline = e.MethodE(detector, ob, key, generation=generation, sequence=sequence, at=at,
                         t_up=t_up, passive=passive, passive_start=passive_start,
                         up=up, source_observation=ob)
    trace = []
    anchor = previous = prior_hashes = start = None
    screened = True
    count = 0
    veto = None
    fields = {'generation', 'sequence', 'at', 'now', 'sender_new', 'gap_verified'}
    for image, metadata in events:
        if (set(metadata) != fields or type(metadata['sender_new']) is not bool
                or type(metadata['gap_verified']) is not bool):
            raise ValueError('expected complete acquisition facts only')
        rec = baseline.observe(image, **metadata)
        if baseline.first_failure:
            break
        if rec is None:  # cached publication or before release
            continue
        f = baseline.last_frame
        hashes = jacket_hashes(f.parts['jacket']) if f.parts else None
        row = dict(sequence=rec['sequence'], at=rec['at'], quality=f.quality_ready,
                   levels=f.levels, slot=f.slot, badge=f.badge.get('status'), reason=f.reason,
                   hashes=hashes, movement=rec['movement'])
        trace.append(row)
        if key == 'DOWN':
            aligned = rec['movement'] == 'one_row' and rec['row']['pairs']['expected']['text'] == 'match'
        else:
            row['horizontal'] = horizontal_evidence(first, f, 1 if key == up else -1)
            aligned = row['horizontal'] == 'consistent'
        valid = (aligned and f.kind == 'chart' and f.identity_ready and f.badge['status'] == 'match'
                 and all(hashes))
        if not valid:
            if count:
                veto = 'lost_destination_evidence'
            continue
        cap._parts_check(f.parts)
        if (count and e._detail_change(previous, f) == 'refinement'
                and _same_identity(previous, f) and _same_identity(anchor, f)):
            count = 0
        if count and (hashes != prior_hashes or not _coherent(anchor, f) or not _coherent(previous, f)):
            veto = 'unstable_destination'
        if not count:
            anchor, start = f, rec['at']
            screened = True
        row['signal'] = bool(review_signal(f) and not (key == 'DOWN' and e._same_center(first, f)))
        screened = screened and row['signal']
        count += 1
        previous, prior_hashes = f, hashes
    report = baseline.finish(incomplete=incomplete)
    profiles = {}
    for name, current in report['profiles'].items():
        changed = report['first_change_at']
        stable = bool(not (veto or incomplete or report['first_failure']) and count >= 3
                      and changed is not None and (passive or changed <= current['arrival_deadline'])
                      and baseline.at >= start + current['settle_seconds'])
        profiles[name] = dict(e_movement=current['movement_confirmed'],
                              e_candidate=current['capture_possible_at'] is not None,
                              hash_movement=stable, hash_review=stable and screened and not passive,
                              linkage='manual_only', next_key_permission='not_authorized')
    return dict(profiles=profiles, frames=trace, failure=report['first_failure'], veto=veto)
