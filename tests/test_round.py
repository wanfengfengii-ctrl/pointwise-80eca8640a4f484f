import sqlite3
from contextlib import closing

from session.runtime import PeerUnavailable
from tests.round_support import RoundCase


class RelistenRoundTests(RoundCase):
    def test_second_gate_is_ambiguous_and_handed_to_the_duty_officer(self):
        self.prepare()
        admissions = self.admit_all('main', 'P1')
        # The re-listening dropped the final 门: the surviving 门 is the first one.
        relistened = self.relisten('R', [
            {'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
            {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后。'},
        ])
        self.assertEqual(relistened['new_text'], '请关好门，再确认后。')
        first = self.mark('main', admissions['P1'], 'keep', 3, 4, '门', '闸')
        self.assertEqual(first['peer_sync'], 'ready')
        marginal = self.mark('main', admissions['P1'], 'lost', 9, 10, '门', '闸')
        self.assertEqual(marginal['peer_sync'], 'ready')
        view = self.round()
        kept = self.decision('keep', view=view)
        self.assertEqual((kept['status'], kept['new_start']), ('carried', 3))
        self.assertEqual(kept['old_segment_ids'], ['P1'])
        self.assertEqual(kept['new_segment_ids'], ['N1'])
        lost = self.decision('lost', view=view)
        self.assertEqual(lost['status'], 'review')
        self.assertEqual(lost['candidates'], [])
        self.assertEqual(view['meta']['max_pairs'], 10)
        self.assertEqual(view['meta']['alignments'], 1)
        self.rejects('pending_review', self.approve)

    def test_duplicate_characters_keep_both_guesses_pending(self):
        self.open()
        self.ingest(transcript=[
            {'source_id': 'A', 'start_ms': 0, 'end_ms': 200, 'text': '门门'},
        ])
        admissions = self.admit_all('main', 'P1')
        self.relisten('R', [{'source_id': 'A2', 'start_ms': 0, 'end_ms': 200, 'text': '门'}])
        self.mark('main', admissions['P1'], 'c0', 0, 1, '门', '闸')
        self.mark('main', admissions['P1'], 'c1', 1, 2, '门', '阀')
        view = self.round()
        for request_id in ('c0', 'c1'):
            row = self.decision(request_id, view=view)
            self.assertEqual(row['status'], 'review')
            self.assertEqual(row['candidates'], [{'start': 0, 'end': 1}])
        self.assertEqual(view['meta']['alignments'], 2)

    def test_pins_must_share_one_longest_alignment(self):
        self.open()
        self.ingest(transcript=[{'source_id': 'A', 'start_ms': 0, 'end_ms': 700, 'text': '甲甲甲'}])
        admissions = self.admit_all('main', 'P1')
        self.relisten('R', [{'source_id': 'B', 'start_ms': 0, 'end_ms': 700, 'text': '甲甲甲甲'}])
        accepted = self.pin([[0, 1]])
        self.assertEqual(accepted['pins'], [[0, 1]])
        self.rejects('pins_infeasible', self.pin, [[0, 1], [2, 2]])
        self.pin([])
        self.mark('main', admissions['P1'], 'tail', 2, 3, '甲', '乙')
        # Unpinned, the last 甲 could sit at either of two new positions.
        self.assertEqual(self.decision('tail')['status'], 'review')
        self.assertEqual([item['start'] for item in self.decision('tail')['candidates']], [2, 3])
        # Pinning 0↔1 forces the remaining 甲 into the only slot left.
        forced = self.pin([[0, 1]])
        self.assertEqual((self.decision('tail', view=forced)['status'],
                          self.decision('tail', view=forced)['new_start']), ('carried', 3))

    def test_pin_resolves_a_duplicate(self):
        self.open()
        self.ingest(transcript=[{'source_id': 'A', 'start_ms': 0, 'end_ms': 200, 'text': '门门'}])
        admissions = self.admit_all('main', 'P1')
        self.relisten('R', [{'source_id': 'A2', 'start_ms': 0, 'end_ms': 200, 'text': '门'}])
        self.mark('main', admissions['P1'], 'first', 0, 1, '门', '闸')
        self.mark('main', admissions['P1'], 'second', 1, 2, '门', '阀')
        self.assertEqual(self.decision('first')['status'], 'review')
        self.rejects('unknown_correction', self.call, 'main', 'abandon',
                     session_id=self.session_id, batch_id='morning', relisten_id='R',
                     station_id='M', request_id='missing')
        pinned = self.pin([[0, 0]])
        self.assertEqual(pinned['pins'], [[0, 0]])
        self.assertEqual(self.decision('first', view=pinned)['status'], 'carried')
        self.assertEqual(self.decision('second', view=pinned)['status'], 'review')

    def test_abandon_unresolved_then_sign(self):
        self.prepare()
        admissions = self.admit_all('main', 'P1')
        self.relisten('R', [
            {'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
            {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后。'},
        ])
        self.mark('main', admissions['P1'], 'keep', 3, 4, '门', '闸')
        self.mark('main', admissions['P1'], 'lost', 9, 10, '门', '闸')
        self.rejects('correction_resolved', self.call, 'main', 'abandon',
                     session_id=self.session_id, batch_id='morning', relisten_id='R',
                     station_id='M', request_id='keep')
        abandoned = self.call('main', 'abandon', session_id=self.session_id, batch_id='morning',
                              relisten_id='R', station_id='M', request_id='lost')
        self.assertEqual(abandoned['abandoned'], [['M', 'lost']])
        self.assertEqual(self.decision('lost', view=abandoned)['status'], 'abandoned')
        approved = self.approve()
        self.assertEqual(approved['approval']['approval_id'], 'AP')
        self.assertTrue(approved['approval']['valid'])
        signed = self.sign()
        self.assertEqual([line['segment_id'] for line in signed['lines']], ['N1'])
        line = signed['lines'][0]
        self.assertEqual(line['text'], '请关好闸，再确认后。')
        self.assertEqual(line['start_ms'], 0)
        self.assertEqual(line['end_ms'], 900)
        self.assertEqual([correction['request_id'] for correction in line['corrections']], ['keep'])
        self.assertEqual(self.read('release', 'REL'), signed)

    def test_registration_rules(self):
        self.prepare()
        admissions = self.admit_all('main', 'P1')
        self.relisten('R', [{'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
                            {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后。'}])
        first = self.mark('main', admissions['P1'], 'a', 0, 2, '请关', '恭关')
        self.assertEqual(self.mark('main', admissions['P1'], 'a', 0, 2, '请关', '恭关')['mark'], first['mark'])
        self.rejects('request_conflict', self.mark, 'main', admissions['P1'], 'a', 0, 2, '请关', '请过')
        self.rejects('overlap', self.mark, 'main', admissions['P1'], 'b', 1, 3, '关好', '关停')
        self.rejects('invalid_correction', self.mark, 'main', admissions['P1'], 'c', 0, 2, '请关好', 'x')
        self.rejects('invalid_correction', self.mark, 'main', admissions['P1'], 'd', 5, 5, '', 'x')
        # Empty replacement text is a deletion and stays valid.
        deletion = self.mark('main', admissions['P1'], 'del', 3, 4, '门', '')
        self.assertEqual(deletion['mark']['replacement'], '')
        self.assertEqual(first['mark']['old_start'], 0)
        self.assertEqual(first['mark']['admission_id'], admissions['P1']['admission_id'])

    def test_corrections_from_both_desks(self):
        self.prepare(secondary_credit=1)
        main = self.admit_all('main', 'P1')
        secondary = self.admit_all('secondary', 'P1')
        self.relisten('R', [{'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
                            {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后。'}])
        self.mark('secondary', secondary['P1'], 'keep', 3, 4, '门', '闸')
        self.mark('main', main['P1'], 'keep', 0, 1, '请', '请')
        self.rejects('overlap', self.mark, 'secondary', secondary['P1'], 'other', 0, 1, '请', '倾')
        view = self.round()
        self.assertEqual(self.decision('keep', station_id='S', view=view)['status'], 'carried')
        self.assertEqual(self.decision('keep', station_id='M', view=view)['status'], 'carried')
        self.approve()
        signed = self.sign()
        corrections = signed['lines'][0]['corrections']
        self.assertEqual([(item['station_id'], item['request_id']) for item in corrections],
                         [('M', 'keep'), ('S', 'keep')])

    def test_cross_segment_replacement_stays_in_first_segment(self):
        self.open()
        self.ingest(transcript=[{'source_id': 'A', 'start_ms': 0, 'end_ms': 1500, 'text': '甲乙丙丁'}])
        admissions = self.admit_all('main', 'P1')
        relistened = self.relisten('R', [
            {'source_id': 'B1', 'start_ms': 0, 'end_ms': 800, 'text': '甲乙'},
            {'source_id': 'B2', 'start_ms': 950, 'end_ms': 1500, 'text': '丙丁'},
        ])
        self.assertEqual([segment['segment_id'] for segment in relistened['segments']], ['N1', 'N2'])
        self.mark('main', admissions['P1'], 'across', 1, 3, '乙丙', '戊')
        row = self.decision('across')
        self.assertEqual((row['status'], row['new_start'], row['new_end']), ('carried', 1, 3))
        self.assertEqual(row['new_segment_ids'], ['N1', 'N2'])
        self.approve()
        signed = self.sign()
        first, second = signed['lines']
        self.assertEqual((first['text'], first['start_ms'], first['end_ms']), ('甲戊', 0, 800))
        self.assertEqual((second['text'], second['start_ms'], second['end_ms']), ('丁', 950, 1500))
        self.assertTrue(first['corrections'][0]['holds_replacement'])
        self.assertFalse(second['corrections'][0]['holds_replacement'])
        self.assertIsNone(second['corrections'][0]['text_start'])
        # Provenance keeps the original characters a segment actually kept.
        self.assertEqual([(item['kind'], item['old_start'], item['old_end'])
                          for item in second['provenance']], [('kept', 3, 4)])

    def test_sign_requires_approval_and_frozen_decisions(self):
        self.prepare()
        admissions = self.admit_all('main', 'P1')
        self.relisten('R', [{'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
                            {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后。'}])
        self.mark('main', admissions['P1'], 'keep', 3, 4, '门', '闸')
        self.rejects('not_approved', self.sign)
        self.approve()
        self.rejects('round_locked', self.mark, 'main', admissions['P1'], 'extra', 9, 10, '门', '闸')
        # Decisions changed underneath an approval are no longer valid.
        self.call('main', 'reopen', session_id=self.session_id, batch_id='morning', relisten_id='R')
        self.rejects('not_approved', self.sign)
        self.approve('AP2')
        self.rejects('not_approved', self.sign, 'REL', 'AP')
        signed = self.sign('REL', 'AP2')
        self.assertEqual(signed['approval_id'], 'AP2')
        self.assertEqual(self.sign('REL', 'AP2'), signed)
        self.rejects('request_conflict', self.sign, 'REL', 'AP2', 'other')
        self.rejects('unknown_relisten', self.call, 'main', 'reopen', session_id=self.session_id,
                     batch_id='morning', relisten_id='R1')
        # An approved round may be reopened again; the earlier draft stays readable.
        again = self.call('main', 'reopen', session_id=self.session_id, batch_id='morning',
                          relisten_id='R')
        self.assertEqual((again['reopen_count'], again['approval']), (2, None))
        self.assertEqual(self.read('release', 'REL'), signed)
        self.rejects('not_approved', self.sign, 'REL3', 'AP2')

    def test_reopen_keeps_drafts_and_signings(self):
        self.prepare()
        admissions = self.admit_all('main', 'P1')
        self.relisten('R', [{'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
                            {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后。'}])
        self.mark('main', admissions['P1'], 'keep', 3, 4, '门', '闸')
        self.approve()
        first = self.sign('REL')
        reopened = self.call('main', 'reopen', session_id=self.session_id, batch_id='morning',
                             relisten_id='R')
        self.assertIsNone(reopened['approval'])
        self.assertEqual(reopened['reopen_count'], 1)
        self.assertEqual(reopened['decisions'], self.round()['decisions'])
        self.assertEqual(self.read('release', 'REL'), first)
        self.rejects('not_approved', self.call, 'main', 'reopen', session_id=self.session_id,
                     batch_id='morning', relisten_id='R')
        self.approve('AP2')
        second = self.sign('REL2', 'AP2')
        self.assertEqual(second['lines'], first['lines'])
        self.assertEqual(second['approval_id'], 'AP2')
        self.assertEqual(self.read('release', 'REL'), first)
        self.assertEqual(self.read('release', 'REL2'), second)
        self.desks.restart('main')
        self.assertEqual(self.read('release', 'REL'), first)
        self.assertEqual(self.round()['reopen_count'], 1)

    def test_replayed_requests_do_not_change_signed_results(self):
        self.prepare()
        admissions = self.admit_all('main', 'P1')
        self.relisten('R', [{'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
                            {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后。'}])
        first = self.mark('main', admissions['P1'], 'keep', 3, 4, '门', '闸')
        replay = self.mark('main', admissions['P1'], 'keep', 3, 4, '门', '闸')
        self.assertEqual(first['mark'], replay['mark'])
        approved = self.approve()
        signed = self.sign()
        self.desks.drop_reply('main', 'sign', release_id='REL')
        with self.assertRaises(PeerUnavailable):
            self.sign()
        self.desks.restart('main')
        self.assertEqual(self.sign(), signed)
        self.assertEqual(self.approve()['fingerprint'], approved['fingerprint'])
        self.assertEqual(self.read('release', 'REL'), signed)
        self.assertEqual(self.round()['decisions'], approved['decisions'])

    def test_failed_write_leaves_no_partial_round(self):
        self.prepare()
        admissions = self.admit_all('main', 'P1')
        self.relisten('R', [{'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
                            {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后。'}])
        self.mark('main', admissions['P1'], 'keep', 3, 4, '门', '闸')
        self.approve()
        with closing(sqlite3.connect(self.desks.db_path('main'))) as db:
            db.executescript('''
                CREATE TABLE guard_parent (value INTEGER PRIMARY KEY);
                CREATE TABLE guard (value INTEGER REFERENCES guard_parent(value)
                                    DEFERRABLE INITIALLY DEFERRED);
                CREATE TRIGGER fail_sign AFTER INSERT ON archive
                WHEN NEW.kind = 'release' AND NEW.record_id = 'BAD'
                BEGIN INSERT INTO guard VALUES (1); END;
            ''')
        error = self.rejects('storage_error', self.sign, 'BAD')
        self.assertEqual(error.status, 500)
        self.rejects('unknown_record', self.read, 'release', 'BAD')
        with closing(sqlite3.connect(self.desks.db_path('main'))) as db:
            db.execute('DROP TRIGGER fail_sign')
        self.assertEqual(self.sign('BAD')['lines'], self.sign('REL')['lines'])

    def test_desks_overlapping_marks_wait_for_the_duty_officer(self):
        self.prepare(secondary_credit=1)
        main = self.admit_all('main', 'P1')['P1']
        secondary = self.admit_all('secondary', 'P1')['P1']
        self.relisten('R', [{'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
                            {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后。'}])
        self.mark('main', main, 'theirs', 0, 4, '请关好门', '请关门')
        # A partitioned desk delivers a correction the first desk never saw.
        self.desks.call('main', '_round-mark', mark={
            'session_id': self.session_id, 'batch_id': 'morning', 'station_id': 'S',
            'request_id': 'mine', 'admission_id': secondary['admission_id'],
            'old_start': 3, 'old_end': 4, 'original': '门', 'replacement': '闸'})
        view = self.round()
        for request_id, station_id in (('mine', 'S'), ('theirs', 'M')):
            row = self.decision(request_id, station_id, view=view)
            self.assertEqual((row['status'], row['conflict']), ('review', True))
        self.rejects('pending_review', self.approve)
        self.call('main', 'abandon', session_id=self.session_id, batch_id='morning',
                  relisten_id='R', station_id='M', request_id='theirs')
        settled = self.round()
        self.assertEqual(self.decision('theirs', 'M', view=settled)['status'], 'abandoned')
        self.assertEqual(self.decision('mine', 'S', view=settled)['status'], 'carried')
        self.assertFalse(self.decision('mine', 'S', view=settled)['conflict'])
        approved = self.approve()
        self.assertEqual(approved['approval']['approval_id'], 'AP')
        self.assertEqual(self.sign()['lines'][0]['text'], '请关好闸，再确认后。')

    def test_signed_round_stays_readable_after_close(self):
        self.prepare()
        admissions = self.admit_all('main', 'P1')
        self.relisten('R', [{'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
                            {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后。'}])
        self.mark('main', admissions['P1'], 'keep', 3, 4, '门', '闸')
        self.approve()
        signed = self.sign()
        shift = self.local('main', 'close', handover_id='H1')
        self.assertEqual(shift['state'], 'closed')
        self.assertEqual(self.read('release', 'REL'), signed)
        self.assertEqual(self.round()['decisions'],
                         [{'request_id': 'keep', 'station_id': 'M', 'admission_id': 1,
                           'old_start': 3, 'old_end': 4, 'original': '门', 'replacement': '闸',
                           'status': 'carried', 'conflict': False,
                           'candidates': [{'start': 3, 'end': 4}],
                           'new_start': 3, 'new_end': 4, 'old_segment_ids': ['P1'],
                           'new_segment_id': 'N1', 'new_segment_ids': ['N1']}])
        self.rejects('session_closed', self.mark, 'main', admissions['P1'], 'late', 0, 1, '请', '恭')
        self.rejects('session_closed', self.relisten, 'R2', [
            {'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
            {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后。'}])
        self.desks.restart('main')
        self.assertEqual(self.read('release', 'REL'), signed)
        self.assertEqual(self.local('main', 'read', kind='handover', record_id='H1'), shift)

    def test_round_and_mark_replicate_to_the_other_desk(self):
        self.prepare(secondary_credit=1)
        secondary = self.admit_all('secondary', 'P1')
        self.relisten('R', [{'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
                            {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后。'}])
        self.mark('secondary', secondary['P1'], 'keep', 3, 4, '门', '闸')
        remote = self.call('main', 'round', session_id=self.session_id, batch_id='morning',
                           relisten_id='R')
        self.assertEqual([item['request_id'] for item in remote['decisions']], ['keep'])
        self.assertEqual(remote['new_text'], '请关好门，再确认后。')
        self.pin([[3, 3]])
        self.assertEqual(self.call('secondary', 'round', session_id=self.session_id,
                                   batch_id='morning', relisten_id='R')['pins'], [[3, 3]])
        # Duty decisions belong to the main desk; the re-listening desk only reads them.
        self.rejects('unknown_operation', self.call, 'secondary', 'pin', session_id=self.session_id,
                     batch_id='morning', relisten_id='R', pins=[])

    def test_batch_limit_and_bad_round(self):
        self.prepare()
        self.admit_all('main', 'P1')
        self.rejects('unknown_batch', self.call, 'main', 'relisten', session_id=self.session_id,
                     batch_id='nope', relisten_id='R',
                     transcript=[{'source_id': 'X', 'start_ms': 0, 'end_ms': 1, 'text': 'x'}])
        long_text = '长' * 501
        self.rejects('batch_too_long', self.relisten, 'R', [
            {'source_id': 'X', 'start_ms': 0, 'end_ms': 1, 'text': long_text}])
        self.relisten('R', [{'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
                            {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后门。'}])
        self.rejects('unknown_relisten', self.round, 'missing')
        same = self.relisten('R', [{'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
                                   {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后门。'}])
        self.assertEqual(same['relisten_id'], 'R')
        self.rejects('request_conflict', self.relisten, 'R', [
            {'source_id': 'Z', 'start_ms': 0, 'end_ms': 400, 'text': '别的。'}])
        manifest = self.local('secondary', 'manifest')['segments']
        self.assertEqual(len(manifest), 1)
        self.assertEqual(self.local('secondary', 'round', batch_id='morning', relisten_id='R')['new_text'],
                         '请关好门，再确认后门。')
