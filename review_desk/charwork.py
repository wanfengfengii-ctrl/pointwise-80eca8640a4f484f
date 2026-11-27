"""Character-interval corrections carried across a re-listened batch.

A correction reuses the admission number of the segment it belongs to and
registers a non-empty half-open character interval in the old batch string, the
original characters and the replacement characters.  All corrections of one
batch are non-overlapping and are stored under the original request identifier
so a lost reply can be replayed without changing the outcome.

The duty officer may pin old/new character positions that must pair.  Pins are
accepted only when they can all appear together in one original longest
alignment.  A correction is carried automatically only when every longest
alignment admitted by the pins maps its whole old interval onto one and the same
contiguous new interval; otherwise every position that can still carry it fully
is listed and the correction awaits a duty decision.  Unresolved corrections may
be explicitly abandoned.  Approval freezes the decision set; signing is only
allowed after approval, and reopening keeps drafts, corrections and signings.
"""

import hashlib
import json

from review_desk.worklog import get_admission
from segments.alignment import Aligner, AlignmentError
from segments.manifest import get_segment
from segments.relisten import old_batch_view, require_batch, require_relisten
from session.stations import Problem, integer, require_open_session, require_station, text_value, transaction

KEY_SEPARATOR = '\x1f'


# -- corrections ----------------------------------------------------------

def mark_key(station_id, request_id):
    return f'{station_id}{KEY_SEPARATOR}{request_id}'


def _mark(row):
    return {key: row[key] for key in
            ('session_id', 'batch_id', 'station_id', 'request_id', 'admission_id',
             'old_start', 'old_end', 'original', 'replacement')}


def find_mark(db, session_id, batch_id, station_id, request_id):
    row = db.execute(
        'SELECT * FROM round_marks WHERE session_id = ? AND batch_id = ? AND station_id = ? '
        'AND request_id = ?', (session_id, batch_id, station_id, request_id),
    ).fetchone()
    return _mark(row) if row is not None else None


def list_marks(db, session_id, batch_id=None):
    if batch_id is None:
        rows = db.execute('SELECT * FROM round_marks WHERE session_id = ? '
                          'ORDER BY batch_id, old_start, station_id, request_id',
                          (session_id,)).fetchall()
    else:
        rows = db.execute('SELECT * FROM round_marks WHERE session_id = ? AND batch_id = ? '
                          'ORDER BY old_start, station_id, request_id',
                          (session_id, batch_id)).fetchall()
    return [_mark(row) for row in rows]


def _same(left, right):
    return all(left[key] == right[key] for key in
               ('station_id', 'admission_id', 'old_start', 'old_end', 'original', 'replacement'))


def _store(db, record, *, check_overlap):
    for key in ('session_id', 'batch_id', 'station_id', 'request_id'):
        text_value(record.get(key), key)
    integer(record.get('admission_id'), 'admission_id', 1)
    integer(record.get('old_start'), 'old_start')
    integer(record.get('old_end'), 'old_end')
    if not isinstance(record.get('original'), str) or not isinstance(record.get('replacement'), str):
        raise Problem('invalid_request', 'original and replacement must be text', 400)
    session_id, batch_id = record['session_id'], record['batch_id']
    require_batch(db, session_id, batch_id)
    old_text, _ = old_batch_view(db, session_id, batch_id)
    start, end = record['old_start'], record['old_end']
    if not (0 <= start < end <= len(old_text)):
        raise Problem('invalid_correction',
                      'The old interval must be non-empty and inside the old batch text', 400)
    if record['original'] != old_text[start:end]:
        raise Problem('invalid_correction',
                      'The original characters must equal the old batch text over the interval', 400)
    prior = find_mark(db, session_id, batch_id, record['station_id'], record['request_id'])
    if prior is not None:
        if _same(prior, record):
            return prior
        raise Problem('request_conflict', 'Correction identifier already refers to another correction')
    if check_overlap:
        for other in list_marks(db, session_id, batch_id):
            if start < other['old_end'] and other['old_start'] < end:
                raise Problem('overlap', 'Corrections of one batch must not overlap', 409)
    db.execute(
        'INSERT INTO round_marks (session_id, batch_id, station_id, request_id, admission_id, '
        'old_start, old_end, original, replacement) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
        (session_id, batch_id, record['station_id'], record['request_id'], record['admission_id'],
         start, end, record['original'], record['replacement']),
    )
    return find_mark(db, session_id, batch_id, record['station_id'], record['request_id'])


def submit_mark(db, station_id, admission_id, request_id, old_start, old_end, original, replacement):
    """A desk registers a correction against one of its own admissions."""
    text_value(station_id, 'station_id')
    integer(admission_id, 'admission_id', 1)
    text_value(request_id, 'request_id')
    integer(old_start, 'old_start')
    integer(old_end, 'old_end')
    if not isinstance(original, str) or not isinstance(replacement, str):
        raise Problem('invalid_request', 'original and replacement must be text', 400)
    with transaction(db):
        admission = get_admission(db, station_id, admission_id)
        session_id = admission['session_id']
        require_station(db, session_id, station_id)
        segment = get_segment(db, session_id, admission['segment_id'])
        if segment is None:
            raise Problem('unknown_segment', 'The admitted segment is no longer in the manifest', 404)
        record = {'session_id': session_id, 'batch_id': segment.batch_id, 'station_id': station_id,
                  'request_id': request_id, 'admission_id': admission_id,
                  'old_start': old_start, 'old_end': old_end,
                  'original': original, 'replacement': replacement}
        if find_mark(db, session_id, record['batch_id'], station_id, request_id) is not None:
            return _store(db, record, check_overlap=False)
        require_open_session(db, session_id)
        rounds = db.execute('SELECT relisten_id FROM relistens WHERE session_id = ? AND batch_id = ?',
                            (session_id, record['batch_id'])).fetchall()
        if any(_settings(db, session_id, record['batch_id'], row['relisten_id'])['approval']
               for row in rounds):
            raise Problem('round_locked', 'A round of this batch is approved; reopen it first', 409)
        return _store(db, record, check_overlap=True)


def install_mark(db, record):
    """Peer replication of a correction; overlaps are settled at the source."""
    with transaction(db):
        return _store(db, record, check_overlap=False)


# -- round settings: pins, abandonment, approval --------------------------

def _empty_settings():
    return {'pins': [], 'abandoned': [], 'approval': None, 'reopened': 0}


def _settings(db, session_id, batch_id, relisten_id):
    row = db.execute('SELECT * FROM round_settings WHERE session_id = ? AND batch_id = ? '
                     'AND relisten_id = ?', (session_id, batch_id, relisten_id)).fetchone()
    if row is None:
        return _empty_settings()
    return {'pins': json.loads(row['pins']), 'abandoned': json.loads(row['abandoned']),
            'approval': json.loads(row['approval']) if row['approval'] else None,
            'reopened': row['reopened']}


def _write_settings(db, session_id, batch_id, relisten_id, settings):
    db.execute(
        'INSERT INTO round_settings (session_id, batch_id, relisten_id, pins, abandoned, approval, reopened) '
        'VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (session_id, batch_id, relisten_id) DO UPDATE SET '
        'pins = excluded.pins, abandoned = excluded.abandoned, approval = excluded.approval, '
        'reopened = excluded.reopened',
        (session_id, batch_id, relisten_id, json.dumps(settings['pins']),
         json.dumps(settings['abandoned']),
         json.dumps(settings['approval']) if settings['approval'] else None, settings['reopened']),
    )


def replace_settings(db, session_id, batch_id, relisten_id, pins, abandoned, approval, reopened):
    """Peer replication of the complete round decision state."""
    settings = {'pins': [list(pair) for pair in pins],
                'abandoned': [[pair[0], pair[1]] for pair in abandoned],
                'approval': approval, 'reopened': reopened}
    _write_settings(db, session_id, batch_id, relisten_id, settings)
    return settings


def require_round(db, session_id, batch_id, relisten_id):
    record = require_relisten(db, session_id, batch_id, relisten_id)
    old_text, _ = old_batch_view(db, session_id, batch_id)
    if old_text != record['old_text']:
        raise Problem('request_conflict', 'Round does not belong to the committed batch text')
    return record


def _locked(settings):
    return settings['approval'] is not None


def require_unlocked(db, session_id, batch_id, relisten_id):
    if _locked(_settings(db, session_id, batch_id, relisten_id)):
        raise Problem('round_locked', 'The round is approved; reopen it before changing decisions', 409)


# -- decisions ------------------------------------------------------------

def _segments_between(segments, start, end):
    return [segment for segment in segments if segment['char_start'] < end and start < segment['char_end']]


def _segment_at(segments, index):
    for segment in segments:
        if segment['char_start'] <= index < segment['char_end']:
            return segment
    return None


def _overlapping(marks, ignored):
    """Keys of corrections that overlap another live correction of the same batch.

    Two desks register corrections independently, so an overlap may only become
    visible once both desks' marks meet.  Such a clash is not thrown away: it is
    handed to the duty officer, who abandons whichever correction should go.
    Abandoned corrections no longer clash with anything.
    """
    live = [mark for mark in marks if mark['key'] not in ignored]
    clashes = set()
    for index, first in enumerate(live):
        for second in live[index + 1:]:
            if first['old_start'] < second['old_end'] and second['old_start'] < first['old_end']:
                clashes.add(first['key'])
                clashes.add(second['key'])
    return clashes


def compute_decisions(db, session_id, batch_id, relisten_id):
    record = require_round(db, session_id, batch_id, relisten_id)
    settings = _settings(db, session_id, batch_id, relisten_id)
    marks = list_marks(db, session_id, batch_id)
    for mark in marks:
        mark['key'] = mark_key(mark['station_id'], mark['request_id'])
    abandoned = {mark_key(station_id, request_id)
                 for station_id, request_id in settings['abandoned']}
    clashes = _overlapping(marks, abandoned)
    aligner = Aligner(record['old_text'], record['new_text'])
    try:
        rows, meta = aligner.analyze(marks, settings['pins'], abandoned)
    except AlignmentError as exc:
        raise Problem(exc.code, str(exc), 409) from exc
    old_segments, new_segments = record['old_segments'], record['segments']
    for row in rows:
        key = row.pop('key', None)
        row['conflict'] = key in clashes and row['status'] != 'abandoned'
        if row['conflict']:
            row['status'] = 'review'
            row['candidates'] = []
        row['old_segment_ids'] = [segment['segment_id'] for segment in
                                  _segments_between(old_segments, row['old_start'], row['old_end'])]
        if row['status'] == 'carried':
            first = _segment_at(new_segments, row['new_start'])
            row['new_segment_id'] = first['segment_id'] if first else None
            row['new_segment_ids'] = [segment['segment_id'] for segment in
                                      _segments_between(new_segments, row['new_start'], row['new_end'])]
        else:
            row['new_segment_id'] = None
            row['new_segment_ids'] = []
    return record, rows, meta, settings


def decision_fingerprint(batch_id, relisten_id, rows, settings):
    payload = {'batch_id': batch_id, 'relisten_id': relisten_id, 'pins': settings['pins'],
               'abandoned': sorted(settings['abandoned']), 'reopened': settings['reopened'],
               'decisions': [[row['station_id'], row['request_id'], row['status'],
                              row['new_start'], row['new_end']] for row in rows]}
    encoded = json.dumps(payload, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def approval_info(batch_id, relisten_id, rows, settings):
    approval = settings['approval']
    fingerprint = decision_fingerprint(batch_id, relisten_id, rows, settings)
    if approval is None:
        return {'approval': None, 'fingerprint': fingerprint}
    return {'approval': {'approval_id': approval['approval_id'],
                         'valid': approval['fingerprint'] == fingerprint,
                         'fingerprint': approval['fingerprint']},
            'fingerprint': fingerprint}


def set_pins(db, session_id, batch_id, relisten_id, pins):
    with transaction(db):
        require_station(db, session_id, role='main')
        record = require_round(db, session_id, batch_id, relisten_id)
        require_open_session(db, session_id)
        require_unlocked(db, session_id, batch_id, relisten_id)
        if not isinstance(pins, list):
            raise Problem('invalid_pins', 'pins must be an array of [old, new] pairs', 400)
        normalized = []
        for index, pair in enumerate(pins):
            if (not isinstance(pair, list) or len(pair) != 2
                    or any(type(value) is not int for value in pair)):
                raise Problem('invalid_pins', f'Pin {index + 1} must be an [old, new] pair of integers', 400)
            normalized.append((pair[0], pair[1]))
        if len(set(normalized)) != len(normalized):
            raise Problem('invalid_pins', 'Pins must be distinct', 400)
        try:
            Aligner(record['old_text'], record['new_text']).check_pins(normalized)
        except AlignmentError as exc:
            raise Problem(exc.code, str(exc), 409) from exc
        settings = _settings(db, session_id, batch_id, relisten_id)
        settings['pins'] = [list(pair) for pair in sorted(normalized)]
        _write_settings(db, session_id, batch_id, relisten_id, settings)
    return round_view(db, session_id, batch_id, relisten_id)


def abandon_mark(db, session_id, batch_id, relisten_id, station_id, request_id):
    text_value(station_id, 'station_id')
    text_value(request_id, 'request_id')
    with transaction(db):
        require_station(db, session_id, role='main')
        require_round(db, session_id, batch_id, relisten_id)
        require_open_session(db, session_id)
        require_unlocked(db, session_id, batch_id, relisten_id)
        record, rows, meta, settings = compute_decisions(db, session_id, batch_id, relisten_id)
        row = next((item for item in rows if item['station_id'] == station_id
                    and item['request_id'] == request_id), None)
        if row is None:
            raise Problem('unknown_correction', 'No registered correction with this identifier', 404)
        if row['status'] == 'carried':
            raise Problem('correction_resolved', 'Only unresolved corrections can be abandoned', 409)
        keys = {tuple(pair) for pair in settings['abandoned']} | {(station_id, request_id)}
        settings['abandoned'] = sorted([list(key) for key in keys])
        _write_settings(db, session_id, batch_id, relisten_id, settings)
    return round_view(db, session_id, batch_id, relisten_id)


def approve_round(db, session_id, batch_id, relisten_id, approval_id):
    text_value(approval_id, 'approval_id')
    with transaction(db):
        require_station(db, session_id, role='main')
        require_open_session(db, session_id)
        record, rows, meta, settings = compute_decisions(db, session_id, batch_id, relisten_id)
        pending = [row['request_id'] for row in rows if row['status'] == 'review']
        if pending:
            raise Problem('pending_review',
                          'Corrections still await a duty decision: ' + ', '.join(pending), 409)
        fingerprint = decision_fingerprint(batch_id, relisten_id, rows, settings)
        approval = settings['approval']
        if approval is not None:
            if approval['approval_id'] == approval_id and approval['fingerprint'] == fingerprint:
                return round_view(db, session_id, batch_id, relisten_id)
            raise Problem('request_conflict', 'Round is already approved under another decision set')
        settings['approval'] = {'approval_id': approval_id, 'fingerprint': fingerprint}
        _write_settings(db, session_id, batch_id, relisten_id, settings)
    return round_view(db, session_id, batch_id, relisten_id)


def reopen_round(db, session_id, batch_id, relisten_id):
    with transaction(db):
        require_station(db, session_id, role='main')
        record, rows, meta, settings = compute_decisions(db, session_id, batch_id, relisten_id)
        if settings['approval'] is None:
            raise Problem('not_approved', 'Only an approved round can be reopened', 409)
        require_open_session(db, session_id)
        settings['approval'] = None
        settings['reopened'] += 1
        _write_settings(db, session_id, batch_id, relisten_id, settings)
    return round_view(db, session_id, batch_id, relisten_id)


def round_view(db, session_id, batch_id, relisten_id):
    record, rows, meta, settings = compute_decisions(db, session_id, batch_id, relisten_id)
    state = approval_info(batch_id, relisten_id, rows, settings)
    releases = []
    for row in db.execute("SELECT record_id, body FROM archive WHERE session_id = ? AND kind = 'release' "
                          "ORDER BY record_id", (session_id,)):
        body = json.loads(row['body'])
        if body.get('batch_id') == batch_id and body.get('relisten_id') == relisten_id:
            releases.append(row['record_id'])
    return {'session_id': session_id, 'batch_id': batch_id, 'relisten_id': relisten_id,
            'old_text': record['old_text'], 'new_text': record['new_text'],
            'old_segments': record['old_segments'], 'segments': record['segments'],
            'pins': settings['pins'], 'abandoned': settings['abandoned'],
            'decisions': rows, 'meta': meta, 'approval': state['approval'],
            'fingerprint': state['fingerprint'], 'reopen_count': settings['reopened'],
            'releases': releases}
