"""Re-listened timed segments submitted under an existing batch and a round id."""

import json
from dataclasses import asdict

from segments.grouping import group_utterances
from segments.manifest import SubtitleSegment, transcript_fingerprint
from segments.validation import validate_transcript
from session.stations import Problem, text_value

MAX_CODE_POINTS = 500


def _batch_segments(db, session_id, batch_id):
    rows = db.execute(
        'SELECT body FROM segments WHERE session_id = ? AND batch_id = ? ORDER BY start_ms, ordinal',
        (session_id, batch_id),
    ).fetchall()
    return [SubtitleSegment(**json.loads(row['body'])) for row in rows]


def require_batch(db, session_id, batch_id):
    text_value(batch_id, 'batch_id')
    row = db.execute('SELECT 1 FROM batches WHERE session_id = ? AND batch_id = ?',
                     (session_id, batch_id)).fetchone()
    if row is None:
        row = db.execute('SELECT 1 FROM segments WHERE session_id = ? AND batch_id = ? LIMIT 1',
                         (session_id, batch_id)).fetchone()
    if row is None:
        raise Problem('unknown_batch', 'No committed batch with this identifier', 404)


def old_batch_view(db, session_id, batch_id):
    """Old batch string and its segments with half-open character spans."""
    segments = _batch_segments(db, session_id, batch_id)
    if not segments:
        raise Problem('unknown_batch', 'No committed batch with this identifier', 404)
    spans, text, offset = [], [], 0
    for segment in segments:
        spans.append({'segment_id': segment.segment_id, 'start_ms': segment.start_ms,
                      'end_ms': segment.end_ms, 'text': segment.text, 'sources': segment.sources,
                      'char_start': offset, 'char_end': offset + len(segment.text)})
        text.append(segment.text)
        offset += len(segment.text)
    return ''.join(text), spans


def new_batch_view(rules, utterances):
    """Group re-listened utterances, concatenating their text with spans."""
    drafts = group_utterances(utterances, rules)
    segments, text, offset = [], [], 0
    for ordinal, draft in enumerate(drafts, 1):
        content = ''.join(item.text for item in draft.sources)
        segments.append({'segment_id': f'N{ordinal}', 'ordinal': ordinal,
                         'start_ms': draft.start_ms, 'end_ms': draft.end_ms, 'text': content,
                         'sources': [asdict(item) for item in draft.sources],
                         'char_start': offset, 'char_end': offset + len(content)})
        text.append(content)
        offset += len(content)
    return ''.join(text), segments


def _record(row):
    return {'relisten_id': row['relisten_id'], 'batch_id': row['batch_id'],
            'fingerprint': row['fingerprint'], **json.loads(row['body'])}


def find_relisten(db, session_id, batch_id, relisten_id):
    row = db.execute(
        'SELECT * FROM relistens WHERE session_id = ? AND batch_id = ? AND relisten_id = ?',
        (session_id, batch_id, relisten_id),
    ).fetchone()
    return _record(row) if row is not None else None


def require_relisten(db, session_id, batch_id, relisten_id):
    record = find_relisten(db, session_id, batch_id, relisten_id)
    if record is None:
        raise Problem('unknown_relisten', 'No committed re-listening round with this identifier', 404)
    return record


def create_relisten(db, session_id, batch_id, relisten_id, utterances, rules):
    text_value(relisten_id, 'relisten_id')
    require_batch(db, session_id, batch_id)
    fingerprint = transcript_fingerprint(utterances)
    prior = find_relisten(db, session_id, batch_id, relisten_id)
    if prior is not None:
        if prior['fingerprint'] != fingerprint:
            raise Problem('request_conflict', 'Round identifier already refers to a different transcript')
        return prior
    old_text, old_segments = old_batch_view(db, session_id, batch_id)
    new_text, segments = new_batch_view(rules, utterances)
    if len(old_text) > MAX_CODE_POINTS:
        raise Problem('batch_too_long', 'The old batch string exceeds 500 code points', 400)
    if len(new_text) > MAX_CODE_POINTS:
        raise Problem('batch_too_long', 'The re-listened string exceeds 500 code points', 400)
    body = {'old_text': old_text, 'old_segments': old_segments,
            'new_text': new_text, 'segments': segments}
    db.execute('INSERT INTO relistens VALUES (?, ?, ?, ?, ?)',
               (session_id, batch_id, relisten_id, fingerprint, json.dumps(body, ensure_ascii=False)))
    return {'relisten_id': relisten_id, 'batch_id': batch_id, 'fingerprint': fingerprint, **body}


def install_relisten(db, session_id, batch_id, relisten_id, fingerprint, body):
    text_value(relisten_id, 'relisten_id')
    prior = find_relisten(db, session_id, batch_id, relisten_id)
    if prior is not None:
        if prior['fingerprint'] != fingerprint:
            raise Problem('request_conflict', 'Round identifier already refers to a different transcript')
        return prior
    db.execute('INSERT INTO relistens VALUES (?, ?, ?, ?, ?)',
               (session_id, batch_id, relisten_id, fingerprint, json.dumps(body, ensure_ascii=False)))
    return find_relisten(db, session_id, batch_id, relisten_id)


def parse_transcript(value):
    return validate_transcript(value)
