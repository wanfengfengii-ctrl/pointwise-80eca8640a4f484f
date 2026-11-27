import unittest

from segments.alignment import Aligner, AlignmentError


def enumerate_alignments(old, new):
    """Every pairwise alignment, for small brute-force cross-checks."""
    results = set()

    def walk(i, j, current):
        if i == len(old) or j == len(new):
            results.add(tuple(current))
            return
        walk(i + 1, j, current)
        walk(i, j + 1, current)
        if old[i] == new[j]:
            current.append((i, j))
            walk(i + 1, j + 1, current)
            current.pop()

    walk(0, 0, [])
    return results


class AlignmentTests(unittest.TestCase):
    def test_duplicate_characters_stay_ambiguous(self):
        aligner = Aligner('门门', '门')
        self.assertEqual(aligner.max_pairs, 1)
        corrections = [
            {'request_id': 'a', 'station_id': 'M', 'admission_id': 1,
             'old_start': 0, 'old_end': 1, 'original': '门', 'replacement': '闸'},
            {'request_id': 'b', 'station_id': 'M', 'admission_id': 1,
             'old_start': 1, 'old_end': 2, 'original': '门', 'replacement': '阀'},
        ]
        rows, meta = aligner.analyze(corrections)
        self.assertEqual(meta['alignments'], 2)
        self.assertEqual([row['status'] for row in rows], ['review', 'review'])
        for row in rows:
            self.assertEqual(row['candidates'], [{'start': 0, 'end': 1}])
            self.assertIsNone(row['new_start'])

    def test_pins_that_cannot_share_one_longest_alignment_are_refused(self):
        aligner = Aligner('aaa', 'aaaa')
        self.assertEqual(aligner.check_pins([(0, 1)]), ([(0, 1)], 1))
        self.assertEqual(aligner.check_pins([(2, 2)]), ([(2, 2)], 1))
        with self.assertRaises(AlignmentError) as caught:
            aligner.check_pins([(0, 1), (2, 2)])
        self.assertEqual(caught.exception.code, 'pins_infeasible')

    def test_carried_only_when_every_longest_alignment_agrees(self):
        aligner = Aligner('请关好门，再确认后门。', '请关好门，再确认后。')
        unique = aligner.analyze([{'request_id': 'first', 'station_id': 'M', 'admission_id': 1,
                                   'old_start': 3, 'old_end': 4, 'original': '门',
                                   'replacement': '闸'}])[0][0]
        self.assertEqual((unique['status'], unique['new_start']), ('carried', 3))
        dangling = aligner.analyze([{'request_id': 'second', 'station_id': 'M', 'admission_id': 1,
                                     'old_start': 9, 'old_end': 10, 'original': '门',
                                     'replacement': '闸'}])[0][0]
        self.assertEqual(dangling['status'], 'review')
        self.assertEqual(dangling['candidates'], [])

    def test_against_brute_force(self):
        alphabet = '门后。'
        for old_length in range(0, 5):
            for new_length in range(0, 5):
                for old in map(''.join, _product(alphabet, old_length)):
                    for new in map(''.join, _product(alphabet, new_length)):
                        every = enumerate_alignments(old, new)
                        longest = max((len(item) for item in every), default=0)
                        maximal = [item for item in every if len(item) == longest]
                        aligner = Aligner(old, new)
                        self.assertEqual(aligner.max_pairs, longest)
                        points = [(i, j) for i in range(old_length) for j in range(new_length)
                                  if old[i] == new[j]]
                        for pins in [()] + [(point,) for point in points]:
                            admitted = [item for item in maximal
                                        if all(pin in item for pin in pins)]
                            if not admitted:
                                with self.assertRaises(AlignmentError):
                                    aligner.check_pins(pins)
                                continue
                            ordered, count = aligner.check_pins(pins)
                            self.assertEqual(ordered, sorted(pins))
                            self.assertEqual(count, len(admitted))
                            self._check_interval(aligner, old, new, admitted, pins)

    def _check_interval(self, aligner, old, new, admitted, pins):
        for start in range(len(old)):
            for end in range(start + 1, len(old) + 1):
                starts, whole = set(), True
                for alignment in admitted:
                    mapping = dict(alignment)
                    positions = [mapping.get(index) for index in range(start, end)]
                    if None in positions or positions != list(
                            range(positions[0], positions[0] + len(positions))):
                        whole = False
                    else:
                        starts.add(positions[0])
                correction = {'request_id': 'x', 'station_id': 'M', 'admission_id': 1,
                              'old_start': start, 'old_end': end, 'original': old[start:end],
                              'replacement': '改'}
                row = aligner.analyze([correction], pins)[0][0]
                self.assertEqual({candidate['start'] for candidate in row['candidates']}, starts,
                                 (old, new, start, end))
                agree = whole and len(starts) == 1
                self.assertEqual(row['status'], 'carried' if agree else 'review', (old, new, start, end))

def _product(alphabet, length):
    if length == 0:
        return ['']
    previous = _product(alphabet, length - 1)
    return [item + char for item in previous for char in alphabet]


if __name__ == '__main__':
    unittest.main()
