from tests.support import DeskCase


class RoundCase(DeskCase):
    """Shared helpers for re-listening round tests."""

    OLD_TEXT = '请关好门，再确认后门。'

    def prepare(self, **opening):
        self.open(**opening)
        transcript = [
            {'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
            {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后门。'},
        ]
        return self.ingest(transcript=transcript)['segments']

    def admit_all(self, role, *segment_ids):
        prefix = {'main': 'M', 'secondary': 'S'}[role]
        return {segment_id: self.admit(role, segment_id, f'{prefix}-{segment_id}')
                for segment_id in segment_ids}

    def relisten(self, relisten_id, transcript):
        return self.call('main', 'relisten', session_id=self.session_id, batch_id='morning',
                         relisten_id=relisten_id, transcript=transcript)

    def mark(self, role, admission, request_id, start, end, original, replacement):
        return self.call(role, 'mark', station_id=admission['station_id'],
                         admission_id=admission['admission_id'], request_id=request_id,
                         old_start=start, old_end=end, original=original, replacement=replacement)

    def round(self, relisten_id='R'):
        return self.call('main', 'round', session_id=self.session_id, batch_id='morning',
                         relisten_id=relisten_id)

    def decision(self, request_id, station_id='M', view=None):
        view = view or self.round()
        return next(item for item in view['decisions']
                    if (item['request_id'], item['station_id']) == (request_id, station_id))

    def approve(self, approval_id='AP', relisten_id='R'):
        return self.call('main', 'approve', session_id=self.session_id, batch_id='morning',
                         relisten_id=relisten_id, approval_id=approval_id)

    def sign(self, release_id='REL', approval_id='AP', relisten_id='R'):
        return self.call('main', 'sign', session_id=self.session_id, batch_id='morning',
                         relisten_id=relisten_id, release_id=release_id,
                         approval_id=approval_id)['release']

    def pin(self, pins, relisten_id='R'):
        return self.call('main', 'pin', session_id=self.session_id, batch_id='morning',
                         relisten_id=relisten_id, pins=pins)
