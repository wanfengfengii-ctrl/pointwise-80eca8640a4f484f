"""Character alignments between an old batch text and a re-listened batch text.

The whole batch is paired character by character, in order, keeping the number
of equal-character pairs maximal (a longest common subsequence).  Alignments are
never enumerated: dynamic programs record the LCS length of every prefix/suffix
pair and, on demand, how many longest alignments pass through each of them.  A
correction can therefore be classified from table lookups alone even when the
number of longest alignments is astronomical.
"""

class AlignmentError(ValueError):
    """A forced set of positions cannot belong to one longest alignment."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class _Tables:
    """LCS lengths and longest-alignment counts for one pair of substrings."""

    __slots__ = ('old', 'new', 'n', 'm', 'pre', 'suf', '_prew', '_sufw')

    def __init__(self, old, new):
        self.old, self.new = old, new
        n, m = self.n, self.m = len(old), len(new)
        pre = [[0] * (m + 1) for _ in range(n + 1)]
        for i in range(1, n + 1):
            char = old[i - 1]
            row, above = pre[i], pre[i - 1]
            for j in range(1, m + 1):
                if char == new[j - 1]:
                    row[j] = above[j - 1] + 1
                else:
                    left = row[j - 1]
                    row[j] = left if left >= above[j] else above[j]
        suf = [[0] * (m + 1) for _ in range(n + 1)]
        for i in range(n - 1, -1, -1):
            char = old[i]
            row, below = suf[i], suf[i + 1]
            for j in range(m - 1, -1, -1):
                if char == new[j]:
                    row[j] = below[j + 1] + 1
                else:
                    right = row[j + 1]
                    row[j] = right if right >= below[j] else below[j]
        self.pre, self.suf = pre, suf
        self._prew = self._sufw = None

    @property
    def length(self):
        return self.pre[self.n][self.m]

    def _build_prew(self):
        n, m, pre, old, new = self.n, self.m, self.pre, self.old, self.new
        prew = [[0] * (m + 1) for _ in range(n + 1)]
        for i in range(n + 1):
            prew[i][0] = 1
        for j in range(m + 1):
            prew[0][j] = 1
        for i in range(1, n + 1):
            row, above = prew[i], prew[i - 1]
            plen, prow = pre[i], pre[i - 1]
            char = old[i - 1]
            for j in range(1, m + 1):
                best = plen[j]
                total = 0
                if prow[j] == best:
                    total += above[j]
                if plen[j - 1] == best:
                    total += row[j - 1]
                if prow[j - 1] == best:
                    total -= above[j - 1]
                if char == new[j - 1] and prow[j - 1] + 1 == best:
                    total += above[j - 1]
                row[j] = total
        self._prew = prew
        return prew

    def _build_sufw(self):
        n, m, suf, old, new = self.n, self.m, self.suf, self.old, self.new
        sufw = [[0] * (m + 1) for _ in range(n + 1)]
        for i in range(n + 1):
            sufw[i][m] = 1
        for j in range(m + 1):
            sufw[n][j] = 1
        for i in range(n - 1, -1, -1):
            char = old[i]
            row, below = sufw[i], sufw[i + 1]
            srow, snext = suf[i], suf[i + 1]
            for j in range(m - 1, -1, -1):
                best = srow[j]
                total = 0
                if snext[j] == best:
                    total += below[j]
                if srow[j + 1] == best:
                    total += row[j + 1]
                if snext[j + 1] == best:
                    total -= below[j + 1]
                if char == new[j] and snext[j + 1] + 1 == best:
                    total += below[j + 1]
                row[j] = total
        self._sufw = sufw
        return sufw

    @property
    def prew(self):
        return self._prew if self._prew is not None else self._build_prew()

    @property
    def sufw(self):
        return self._sufw if self._sufw is not None else self._build_sufw()

    @property
    def count(self):
        return self.prew[self.n][self.m]

    def alignment(self):
        """One concrete longest alignment as increasing (old, new) pairs."""
        i, j, pairs = self.n, self.m, []
        pre, old, new = self.pre, self.old, self.new
        while i > 0 and j > 0:
            if old[i - 1] == new[j - 1] and pre[i][j] == pre[i - 1][j - 1] + 1:
                pairs.append((i - 1, j - 1))
                i, j = i - 1, j - 1
            elif pre[i - 1][j] >= pre[i][j - 1]:
                i -= 1
            else:
                j -= 1
        pairs.reverse()
        return pairs


class Aligner:
    """One old/new batch text pair, analysed without enumerating alignments."""

    def __init__(self, old, new):
        self.old, self.new = old, new
        self._full = _Tables(old, new)
        self.max_pairs = self._full.length

    # -- forced positions -------------------------------------------------
    def _chain(self, pins):
        """(pairs, alignment count) for the longest alignments containing pins."""
        previous_old = previous_new = -1
        score, count = len(pins), 1
        for old_index, new_index in pins:
            if not (0 <= old_index < len(self.old) and 0 <= new_index < len(self.new)):
                raise AlignmentError('pins_infeasible', 'A forced position lies outside the batch text')
            if old_index <= previous_old or new_index <= previous_new:
                raise AlignmentError('pins_infeasible', 'Forced positions must not cross')
            if self.old[old_index] != self.new[new_index]:
                raise AlignmentError('pins_infeasible', 'Forced positions must join equal characters')
            tables = _Tables(self.old[previous_old + 1:old_index], self.new[previous_new + 1:new_index])
            score += tables.length
            count *= tables.count
            previous_old, previous_new = old_index, new_index
        tables = _Tables(self.old[previous_old + 1:], self.new[previous_new + 1:])
        return score + tables.length, count * tables.count

    def check_pins(self, pins):
        """Sorted pins and the number of longest alignments admitting all of them."""
        ordered = sorted(tuple(pair) for pair in pins)
        score, count = self._chain(ordered)
        if score != self.max_pairs:
            raise AlignmentError('pins_infeasible',
                                 'The forced positions cannot share one original longest alignment')
        return ordered, count

    # -- gaps between forced positions -----------------------------------
    def _gaps(self, pins):
        boundaries = [(-1, -1)] + pins + [(len(self.old), len(self.new))]
        gaps = []
        for index in range(len(boundaries) - 1):
            old_low, new_low = boundaries[index][0] + 1, boundaries[index][1] + 1
            old_high, new_high = boundaries[index + 1]
            gaps.append({'old_low': old_low, 'old_high': old_high, 'new_low': new_low,
                         'new_high': new_high,
                         'tables': _Tables(self.old[old_low:old_high], self.new[new_low:new_high])})
        return gaps

    def _forced_count(self, gaps, start, end, anchor):
        """Alignments admitting the block pairing; None when the block is impossible."""
        length = end - start
        if anchor < 0 or anchor + length > len(self.new):
            return None
        if self.old[start:end] != self.new[anchor:anchor + length]:
            return None
        total = 1
        for gap in gaps:
            old_low, old_high, new_low, new_high = (gap['old_low'], gap['old_high'],
                                                    gap['new_low'], gap['new_high'])
            forced_low, forced_high = max(start, old_low), min(end, old_high)
            if forced_low >= forced_high:
                total *= gap['tables'].count
                continue
            low, high = forced_low - old_low, forced_high - old_low
            column = anchor + forced_low - start - new_low
            column_end = column + (high - low)
            span = high - low
            if column < 0 or column_end > new_high - new_low:
                return None
            tables = gap['tables']
            if tables.pre[low][column] + span + tables.suf[high][column_end] != tables.length:
                return None
            total *= tables.prew[low][column] * tables.sufw[high][column_end]
        return total

    # -- analysis ---------------------------------------------------------
    def analyze(self, corrections, pins=(), abandoned=()):
        """Classify corrections as carried, awaiting review, or abandoned.

        ``carried`` requires every longest alignment admitted by ``pins`` to map
        the whole old interval onto one and the same contiguous new interval.
        Otherwise the correction stays pending and every new start that can still
        carry it fully is listed for the duty officer.  ``abandoned`` holds the
        keys of the corrections the duty officer has given up on (defaulting to
        the request identifier when a correction carries no explicit key).
        """
        pins, constrained = self.check_pins(pins)
        gaps = self._gaps(pins)
        abandoned = set(abandoned)
        records = []
        for correction in corrections:
            record = {key: correction[key] for key in
                      ('request_id', 'station_id', 'admission_id',
                       'old_start', 'old_end', 'original', 'replacement')}
            record['key'] = correction.get('key', correction['request_id'])
            if record['key'] in abandoned:
                record |= {'status': 'abandoned', 'candidates': [], 'new_start': None, 'new_end': None}
                records.append(record)
                continue
            start, end = correction['old_start'], correction['old_end']
            length = end - start
            candidates = []
            inside = [(old_index, new_index) for old_index, new_index in pins
                      if start <= old_index < end]
            if inside:
                anchor = inside[0][1] - (inside[0][0] - start)
                if all(new_index == anchor + (old_index - start) for old_index, new_index in inside):
                    count = self._forced_count(gaps, start, end, anchor)
                    if count is not None:
                        candidates.append({'start': anchor, 'end': anchor + length, 'count': count})
            else:
                gap = next(item for item in gaps if item['old_low'] <= start and end <= item['old_high'])
                for anchor in range(gap['new_low'], gap['new_high'] - length + 1):
                    count = self._forced_count(gaps, start, end, anchor)
                    if count is not None:
                        candidates.append({'start': anchor, 'end': anchor + length, 'count': count})
            chosen = candidates[0] if len(candidates) == 1 and candidates[0]['count'] == constrained else None
            record['candidates'] = [{'start': item['start'], 'end': item['end']} for item in candidates]
            record['new_start'] = chosen['start'] if chosen else None
            record['new_end'] = chosen['end'] if chosen else None
            record['status'] = 'carried' if chosen else 'review'
            records.append(record)
        meta = {'max_pairs': self.max_pairs, 'alignments': constrained,
                'old_length': len(self.old), 'new_length': len(self.new),
                'pins': [list(pair) for pair in pins]}
        return records, meta

    def frozen_alignment(self, pins=()):
        """One concrete longest alignment admitting every forced position."""
        pins, _ = self.check_pins(pins)
        result, old_low, new_low = [], 0, 0
        for old_index, new_index in pins + [(len(self.old), len(self.new))]:
            tables = _Tables(self.old[old_low:old_index], self.new[new_low:new_index])
            result.extend((old_low + i, new_low + j) for i, j in tables.alignment())
            if (old_index, new_index) != (len(self.old), len(self.new)):
                result.append((old_index, new_index))
            old_low, new_low = old_index + 1, new_index + 1
        return result
