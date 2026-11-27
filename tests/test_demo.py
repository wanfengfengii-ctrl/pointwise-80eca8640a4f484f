import json
import unittest

from tests.round_support import RoundCase
from tests.support import DeskCase, sample


class RongqiaoDemo(DeskCase):
    show_scenario = False

    def test_day_of_broadcast(self):
        segments = self.prepared()
        expected = [['P1', 0, 800, ['S1', 'S2']], ['P2', 900, 1300, ['S3']],
                    ['P3', 1450, 1950, ['S4']], ['P4', 1950, 2200, ['S5']]]
        actual = [[item['segment_id'], item['start_ms'], item['end_ms'],
                   [source['source_id'] for source in item['sources']]] for item in segments]
        self.assertEqual(actual, expected)
        self.assertEqual(self.grant()['available'], 1)
        self.lose_claim_reply()
        second = self.admit('secondary', 'P2', 'S-A')
        self.desks.drop_reply('secondary', '_close-loan', recall_id='R1')
        pending = self.recall()
        self.assertEqual((pending['state'], pending['available']), ('pending', 1))
        self.desks.restart('main')
        self.desks.restart('secondary')
        confirmed = self.recall()
        self.assertEqual((confirmed['available'], confirmed['returned']), (3, 2))
        self.rejects('loan_closed', self.claim, 'Q2')
        self.assertEqual(self.claim()['amount'], 1)
        self.correct('secondary', second, '接下来，请关注河岸。')
        first = self.admit('main', 'P1', 'M-A')
        self.correct('main', first, '欢迎来到榕桥。')
        self.admit('main', 'P3', 'M-B')
        issued = self.issue('B1', 'P2', 'P1')
        self.rejects('needs_revision', self.issue, 'B2', 'P3', 'P1')
        self.assertEqual(self.read('release', 'B1'), issued)
        shift = self.local('main', 'close', handover_id='H1')
        self.desks.restart('main')
        read_back = self.read('handover', 'H1')
        self.assertEqual(read_back, shift)
        self.assertEqual(self.read('release', 'B1'), issued)
        downstream_expected = {
            'caption': [['P1', '欢迎来到榕桥。', ['S1', 'S2']], ['P2', '接下来，请关注河岸。', ['S3']]],
            'desks': [['M', 1, ['P1', 'P3']], ['S', 0, ['P2']]],
            'loan': [1, 2], 'in_progress': [['M', 'P3', 'awaiting_revision']], 'releases': ['B1'],
        }
        downstream_actual = {
            'caption': [[line['segment_id'], line['text'], [source['source_id'] for source in line['sources']]]
                        for line in issued['lines']],
            'desks': [[desk['station_id'], desk['available'], [item['segment_id'] for item in desk['admissions']]]
                      for desk in read_back['desks']],
            'loan': [read_back['loans'][0]['claimed'], read_back['loans'][0]['returned']],
            'in_progress': [[item['station_id'], item['segment_id'], item['phase']]
                            for item in read_back['in_progress']],
            'releases': [item['release_id'] for item in read_back['publications']],
        }
        self.assertEqual(downstream_actual, downstream_expected)
        self.assertEqual(read_back['credit_totals']['available'] + read_back['credit_totals']['used'], 4)
        if self.show_scenario:
            print('POINTWISE_SCENARIO ' + json.dumps({
                'case_id': 'v8.actual_desk_work',
                'input': sample() | {'grant': 3, 'claim': 1, 'admit': [['S', 'P2'], ['M', 'P1'], ['M', 'P3']],
                                     'requested_release_order': ['P2', 'P1']},
                'expected': expected, 'actual': actual,
                'downstream_expected': downstream_expected, 'downstream_actual': downstream_actual,
                'code_paths': ['segments/grouping.py', 'segments/manifest.py', 'review_desk/claims.py',
                               'review_desk/admission.py', 'lending/recall.py', 'release/compose.py',
                               'session/closing.py', 'release/handover.py'],
                'oracle': '手算 S1 至 S5 的段跨度及句界。主台 4-3+2-2=1，副台 0+1-1=0。按实际接段号及正式校改核对稿件和交班。',
            }, ensure_ascii=False), flush=True)


class RelistenRoundDemo(RoundCase):
    """Re-listening demo: duplicate ambiguity, pin conflict and cross-segment signing."""

    show_scenario = False

    def _session(self, name, transcript):
        self.session_id = name
        self.open()
        return self.ingest(transcript=transcript)['segments']

    def test_relistened_round(self):
        report = {}

        # (1) The re-listened subtitle keeps only the first 门 while an old
        # correction targets the second one.  Only the reachable correction is
        # carried; the other is listed for the duty officer and then abandoned.
        self._session('vanish', [
            {'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
            {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后门。'},
        ])
        admission = self.admit_all('main', 'P1')['P1']
        relistened = self.relisten('R', [
            {'source_id': 'S1', 'start_ms': 0, 'end_ms': 400, 'text': '请关好门，'},
            {'source_id': 'S2', 'start_ms': 400, 'end_ms': 900, 'text': '再确认后。'},
        ])
        self.mark('main', admission, 'keep', 3, 4, '门', '闸')
        self.mark('main', admission, 'lost', 9, 10, '门', '闸')
        first = self.round()
        kept, lost = self.decision('keep', view=first), self.decision('lost', view=first)
        crossed = self.rejects('pins_infeasible', self.pin, [[9, 4]])
        self.call('main', 'abandon', session_id=self.session_id, batch_id='morning',
                  relisten_id='R', station_id='M', request_id='lost')
        self.approve()
        line = self.sign()['lines'][0]
        report['vanished'] = {
            'new_text': relistened['new_text'],
            'kept': [kept['status'], kept['new_start'], kept['new_end']],
            'lost': [lost['status'], lost['candidates']],
            'crossed_pin': crossed.code,
            'line': [line['segment_id'], line['text'], line['start_ms'], line['end_ms']],
        }
        self.assertEqual(report['vanished'], {
            'new_text': '请关好门，再确认后。',
            'kept': ['carried', 3, 4],
            'lost': ['review', []],
            'crossed_pin': 'pins_infeasible',
            'line': ['N1', '请关好闸，再确认后。', 0, 900],
        })

        # (2) Two identical characters against a single survivor: both guesses
        # stay pending until a pin names the old character that was kept.
        self._session('duplicate', [{'source_id': 'D1', 'start_ms': 0, 'end_ms': 200, 'text': '门门'}])
        admission = self.admit_all('main', 'P1')['P1']
        self.relisten('R', [{'source_id': 'D2', 'start_ms': 0, 'end_ms': 200, 'text': '门'}])
        self.mark('main', admission, 'first', 0, 1, '门', '闸')
        self.mark('main', admission, 'second', 1, 2, '门', '阀')
        ambiguous = self.round()
        before = [self.decision(name, view=ambiguous) for name in ('first', 'second')]
        pinned = self.pin([[0, 0]])
        after = [self.decision(name, view=pinned) for name in ('first', 'second')]
        report['duplicate'] = {
            'alignments': ambiguous['meta']['alignments'],
            'before': [[row['status'], row['candidates']] for row in before],
            'after': [[row['status'], row['new_start']] for row in after],
        }
        self.assertEqual(report['duplicate'], {
            'alignments': 2,
            'before': [['review', [{'start': 0, 'end': 1}]], ['review', [{'start': 0, 'end': 1}]]],
            'after': [['carried', 0], ['review', None]],
        })

        # (3) Two non-crossing positions are each reachable in a longest
        # alignment, yet forcing both would drop below the maximal pair count.
        self._session('pins', [{'source_id': 'P1', 'start_ms': 0, 'end_ms': 700, 'text': '甲甲甲'}])
        self.relisten('R', [{'source_id': 'P2', 'start_ms': 0, 'end_ms': 700, 'text': '甲甲甲甲'}])
        alone_first = self.pin([[0, 1]])
        alone_last = self.pin([[2, 2]])
        joint = self.rejects('pins_infeasible', self.pin, [[0, 1], [2, 2]])
        report['pins'] = {
            'max_pairs': alone_first['meta']['max_pairs'],
            'first_alone': alone_first['pins'],
            'last_alone': alone_last['pins'],
            'together': joint.code,
            'alignments_when_apart': [alone_first['meta']['alignments'],
                                      alone_last['meta']['alignments']],
        }
        self.assertEqual(report['pins'], {
            'max_pairs': 3,
            'first_alone': [[0, 1]],
            'last_alone': [[2, 2]],
            'together': 'pins_infeasible',
            'alignments_when_apart': [1, 1],
        })

        # (4) A correction spanning a new-segment boundary keeps its replacement
        # in the first segment, the remaining segment drops the old characters
        # and neither segment timing changes.
        self._session('cross', [{'source_id': 'X1', 'start_ms': 0, 'end_ms': 1500, 'text': '甲乙丙丁'}])
        admission = self.admit_all('main', 'P1')['P1']
        relistened = self.relisten('R', [
            {'source_id': 'Y1', 'start_ms': 0, 'end_ms': 800, 'text': '甲乙'},
            {'source_id': 'Y2', 'start_ms': 950, 'end_ms': 1500, 'text': '丙丁'},
        ])
        self.mark('main', admission, 'across', 1, 3, '乙丙', '戊')
        self.approve()
        signed = self.sign()
        report['cross'] = {
            'segments': [[segment['segment_id'], segment['text'], segment['start_ms'],
                          segment['end_ms']] for segment in relistened['segments']],
            'lines': [[line['segment_id'], line['text'], line['start_ms'], line['end_ms'],
                       line['corrections'][0]['holds_replacement']] for line in signed['lines']],
        }
        self.assertEqual(report['cross'], {
            'segments': [['N1', '甲乙', 0, 800], ['N2', '丙丁', 950, 1500]],
            'lines': [['N1', '甲戊', 0, 800, True], ['N2', '丁', 950, 1500, False]],
        })

        expected = {
            'vanished': {
                'new_text': '请关好门，再确认后。',
                'kept': ['carried', 3, 4],
                'lost': ['review', []],
                'crossed_pin': 'pins_infeasible',
                'line': ['N1', '请关好闸，再确认后。', 0, 900],
            },
            'duplicate': {
                'alignments': 2,
                'before': [['review', [{'start': 0, 'end': 1}]],
                           ['review', [{'start': 0, 'end': 1}]]],
                'after': [['carried', 0], ['review', None]],
            },
            'pins': {'max_pairs': 3, 'first_alone': [[0, 1]], 'last_alone': [[2, 2]],
                     'together': 'pins_infeasible', 'alignments_when_apart': [1, 1]},
            'cross': {
                'segments': [['N1', '甲乙', 0, 800], ['N2', '丙丁', 950, 1500]],
                'lines': [['N1', '甲戊', 0, 800, True], ['N2', '丁', 950, 1500, False]],
            },
        }
        self.assertEqual(report, expected)
        if self.show_scenario:
            print('POINTWISE_SCENARIO ' + json.dumps({
                'case_id': 'v9.relisten_round',
                'expected': expected, 'actual': report,
                'code_paths': ['segments/alignment.py', 'segments/relisten.py',
                               'review_desk/charwork.py', 'release/round_sign.py'],
                'oracle': '旧串第二个门在新串中消失，仅可唯一接续的首个门自动接续，第二个门无落点交值班员。'
                          '重复门只能靠钉点消歧；两枚互不相交的钉点各自可行却不能同处最长对齐。'
                          '跨段替换字归入首段，后段扣除所覆盖原字，原时间不变。',
            }, ensure_ascii=False), flush=True)


if __name__ == '__main__':
    RongqiaoDemo.show_scenario = True
    RelistenRoundDemo.show_scenario = True
    unittest.main()
