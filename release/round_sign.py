"""Signing an approved re-listened round into frozen timed segments.

Signing is only possible after approval.  Every new segment freezes the
corrections it actually adopts together with the original-character provenance
of the characters it keeps.  A correction whose new interval crosses segment
boundaries keeps its replacement characters in the first segment; every later
segment drops the original characters its own span covered, and no segment
timing changes.  Reopening keeps earlier drafts, registered corrections and
earlier signings.
"""

from release.archive import find_record, store_publication
from review_desk.charwork import approval_info, compute_decisions
from review_desk.worklog import read_desk_snapshot
from segments.alignment import Aligner
from session.stations import Problem, require_open_session, text_value


def _old_sources(old_segments, old_start, old_end):
    """Old segments and source identifiers covering a half-open old span."""
    hits = []
    for segment in old_segments:
        low, high = max(old_start, segment['char_start']), min(old_end, segment['char_end'])
        if low < high:
            hits.append({'segment_id': segment['segment_id'], 'char_start': low, 'char_end': high,
                         'source_ids': [source['source_id'] for source in segment['sources']]})
    return hits


def _version_map(main, secondary):
    versions = {}
    for snapshot in (main, secondary):
        if snapshot is None:
            continue
        for admission in snapshot.admissions:
            revision = admission['revision']
            versions[(admission['station_id'], admission['admission_id'])] = (
                revision['version'] if revision is not None else 0)
    return versions


def _render_segments(record, decisions, versions):
    """Final text, adopted corrections and provenance per new segment."""
    new_text = record['new_text']
    alignment = Aligner(record['old_text'], new_text).frozen_alignment(record.get('pins', []))
    new_to_old = {new_index: old_index for old_index, new_index in alignment}
    carried = [item for item in decisions if item['status'] == 'carried']
    rendered = []
    for segment in record['segments']:
        low, high = segment['char_start'], segment['char_end']
        chars, provenance, adopted = [], [], []
        index = low
        while index < high:
            crossing = next((item for item in carried
                             if item['new_start'] <= index < item['new_end']), None)
            if crossing is not None:
                if index == crossing['new_start']:
                    block_start = len(chars)
                    chars.append(crossing['replacement'])
                    provenance.append({
                        'kind': 'replacement', 'text_start': block_start, 'text_end': len(chars),
                        'old_start': crossing['old_start'], 'old_end': crossing['old_end'],
                        'request_id': crossing['request_id'], 'station_id': crossing['station_id'],
                        'old_segments': _old_sources(record['old_segments'],
                                                     crossing['old_start'], crossing['old_end']),
                    })
                    adopted.append(_adopted(crossing, versions, block_start, len(chars), True))
                index = min(crossing['new_end'], high)
                continue
            old_index = new_to_old.get(index)
            chars.append(new_text[index])
            text_start = len(chars) - 1
            if (provenance and provenance[-1]['kind'] == 'kept' and old_index is not None
                    and provenance[-1]['old_end'] == old_index
                    and provenance[-1]['text_end'] == text_start):
                provenance[-1]['text_end'] = text_start + 1
                provenance[-1]['old_end'] = old_index + 1
            else:
                provenance.append({
                    'kind': 'kept', 'text_start': text_start, 'text_end': text_start + 1,
                    'old_start': old_index,
                    'old_end': old_index + 1 if old_index is not None else None,
                    'old_segments': (_old_sources(record['old_segments'], old_index, old_index + 1)
                                     if old_index is not None else []),
                })
            index += 1
        for item in carried:
            if item['new_end'] <= low or item['new_start'] >= high:
                continue
            if any((row['station_id'], row['request_id']) == (item['station_id'], item['request_id'])
                   for row in adopted):
                continue
            adopted.append(_adopted(item, versions, None, None, False))
        rendered.append({'segment_id': segment['segment_id'], 'ordinal': segment['ordinal'],
                         'start_ms': segment['start_ms'], 'end_ms': segment['end_ms'],
                         'char_start': low, 'char_end': high, 'text': ''.join(chars),
                         'corrections': adopted, 'provenance': provenance})
    return rendered


def _adopted(decision, versions, text_start, text_end, holds_replacement):
    return {'request_id': decision['request_id'], 'station_id': decision['station_id'],
            'admission_id': decision['admission_id'],
            'version': versions.get((decision['station_id'], decision['admission_id']), 0),
            'old_start': decision['old_start'], 'old_end': decision['old_end'],
            'original': decision['original'], 'replacement': decision['replacement'],
            'new_start': decision['new_start'], 'new_end': decision['new_end'],
            'text_start': text_start, 'text_end': text_end,
            'holds_replacement': holds_replacement}


def sign_round(db, session_id, batch_id, relisten_id, release_id, approval_id, get_secondary=None):
    text_value(release_id, 'release_id')
    text_value(approval_id, 'approval_id')
    prior = find_record(db, session_id, 'release', release_id)
    if prior is not None:
        if (prior.get('kind'), prior.get('batch_id'), prior.get('relisten_id'),
                prior.get('approval_id')) != ('round', batch_id, relisten_id, approval_id):
            raise Problem('request_conflict', 'Release identifier already refers to another draft')
        return prior
    record, decisions, meta, settings = compute_decisions(db, session_id, batch_id, relisten_id)
    approval = settings['approval']
    if approval is None or approval['approval_id'] != approval_id:
        raise Problem('not_approved', 'The round is not approved under this approval identifier', 409)
    state = approval_info(batch_id, relisten_id, decisions, settings)
    if not state['approval']['valid']:
        raise Problem('not_approved', 'The round decisions changed after approval', 409)
    main = read_desk_snapshot(db, session_id)
    versions = _version_map(main, None)
    missing = any((item['station_id'], item['admission_id']) not in versions
                  for item in decisions if item['status'] == 'carried')
    secondary = None
    if missing:
        if get_secondary is None:
            raise Problem('peer_unavailable', 'The other desk could not be confirmed', 503)
        secondary = get_secondary()
        versions = _version_map(main, secondary)
    record = record | {'pins': settings['pins']}
    rendered = _render_segments(record, decisions, versions)
    lines = []
    for segment in rendered:
        first = segment['corrections'][0] if segment['corrections'] else None
        lines.append({'segment_id': segment['segment_id'], 'start_ms': segment['start_ms'],
                      'end_ms': segment['end_ms'], 'batch_id': batch_id, 'relisten_id': relisten_id,
                      'text': segment['text'],
                      'station_id': first['station_id'] if first else None,
                      'admission_id': first['admission_id'] if first else None,
                      'version': first['version'] if first else 0,
                      'corrections': segment['corrections'], 'provenance': segment['provenance']})
    frozen = {'kind': 'round', 'session_id': session_id, 'release_id': release_id,
              'batch_id': batch_id, 'relisten_id': relisten_id, 'approval_id': approval_id,
              'decision_fingerprint': state['fingerprint'],
              'pins': settings['pins'], 'abandoned': settings['abandoned'],
              'old_text': record['old_text'], 'new_text': record['new_text'],
              'segment_ids': [segment['segment_id'] for segment in rendered],
              'segments': rendered, 'lines': lines,
              'meta': {'max_pairs': meta['max_pairs'], 'alignments': meta['alignments']}}
    if prior is not None and prior != frozen:
        raise Problem('request_conflict', 'Release identifier already refers to another signed draft')
    require_open_session(db, session_id)
    store_publication(db, session_id, release_id, frozen)
    return frozen


def install_round_record(db, session_id, record):
    """Peer replication of a signed round draft."""
    prior = find_record(db, session_id, 'release', record['release_id'])
    if prior is not None:
        if prior != record:
            raise Problem('request_conflict', 'Release identifier already refers to another signed draft')
        return prior
    store_publication(db, session_id, record['release_id'], record)
    return record
