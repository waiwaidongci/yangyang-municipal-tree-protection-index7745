import time
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import semantics, workflow
from service.domain import projection


def restriction(identity, tree, center, radius=100, **extra):
    row = {'id': identity, 'scope': 'east-drain', 'tree': tree, 'kind': 'restriction',
           'center': center, 'radius_cm': radius, 'from': '2026-05-01', 'until': '2026-06-01',
           'plan': 'sheet'}
    return dict(semantics.clean(row | extra), id=identity)


def register(identity, tree, center, radius=100):
    return restriction(identity, tree, center, radius, kind='register')


class TreeCountSemantics(unittest.TestCase):
    def test_copied_sheet_for_one_tree_counts_one_head_not_two_rows(self):
        rows = [restriction('willow-original', 'willow', [0, 0]),
                restriction('willow-copy', 'willow', [0, 0])]
        query = semantics.query({'scope': 'east-drain', 'day': '2026-05-15',
                                 'alignment': [[-200, 100], [200, 100]]})
        report = semantics.search(rows, query)
        self.assertEqual(len(report['matches']), 2)          # both sheets still evidenced
        self.assertEqual(report['trees'], ['willow'])
        self.assertEqual(report['tree_count'], 1)

    def test_same_tree_grazing_several_segments_is_one_head(self):
        rows = [restriction('willow', 'willow', [0, 100])]
        query = semantics.query({'scope': 'east-drain', 'day': '2026-05-15',
                                 'alignment': [[-200, 100], [0, 100], [200, 100]]})
        report = semantics.search(rows, query)
        self.assertEqual(report['tree_count'], 1)
        self.assertEqual(report['matches'][0]['affected_segments'], [1, 2])

    def test_distinct_tree_numbers_at_the_same_spot_count_separately(self):
        rows = [restriction('a', 'willow', [0, 100]), restriction('b', 'elm', [0, 100])]
        query = semantics.query({'scope': 'east-drain', 'day': '2026-05-15',
                                 'alignment': [[-200, 100], [200, 100]]})
        report = semantics.search(rows, query)
        self.assertEqual(report['tree_count'], 2)
        self.assertEqual(report['trees'], ['elm', 'willow'])

    def test_head_count_is_invariant_under_equal_scaling(self):
        rows = [restriction('willow', 'willow', [10, 20], 50),
                restriction('elm', 'elm', [-30, 40], 70)]
        base_query = semantics.query({'scope': 'east-drain', 'day': '2026-05-15',
                                      'alignment': [[-200, 0], [200, 0]]})
        base = semantics.search(rows, base_query)
        scaled_rows = [dict(row, center=[c * 4 for c in row['center']],
                            radius_cm=row['radius_cm'] * 4) for row in rows]
        scaled_query = semantics.query(
            {'scope': 'east-drain', 'day': '2026-05-15',
             'alignment': [[p[0] * 4, p[1] * 4] for p in base_query['points']]})
        scaled = semantics.search(scaled_rows, scaled_query)
        self.assertEqual(base['tree_count'], scaled['tree_count'])
        self.assertEqual(base['trees'], scaled['trees'])

    def test_trees_along_dedups_and_respects_the_day_window(self):
        active = restriction('a', 'willow', [0, 100])
        future = restriction('b', 'willow', [0, 100], **{'from': '2026-07-01', 'until': '2026-08-01'})
        points = [[-200, 100], [200, 100]]
        self.assertEqual(semantics.trees_along([active, future], points, '2026-05-15'), {'willow'})
        self.assertEqual(semantics.trees_along([future], points, '2026-05-15'), set())
        self.assertEqual(semantics.trees_along([future], points, '2026-07-15'), {'willow'})


class TreeCountWorkflow(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = Application(Path(folder.name) / 'scout.db', workflow.configure,
                               workflow.ACTIONS, workflow.REPLAY_ACTIONS)

    def _publish(self, edition, entries, generation):
        self.app.dispatch('stage-tree-protection-drawings',
                          {'edition': edition, 'source': 'scout source', 'entries': entries})
        result = self.app.dispatch('publish-tree-protection-index',
                                   {'edition': edition, 'expected_generation': generation})[0]
        return result['generation']

    def _entry(self, identity, tree, center, radius=100):
        return {'id': identity, 'revision': 1, 'scope': 'east-drain', 'kind': 'restriction',
                'tree': tree, 'center': center, 'radius_cm': radius,
                'from': '2026-05-01', 'until': '2026-06-01', 'plan': 'sheet'}

    def test_buffer_query_reports_distinct_trees_even_with_copied_sheets(self):
        entries = [self._entry('willow-original', 'willow', [0, 0]),
                   self._entry('willow-copy', 'willow', [0, 0]),
                   self._entry('elm', 'elm', [400, 0])]
        self._publish('edition-one', entries, 0)
        west = {'scope': 'east-drain', 'day': '2026-05-15',
                'alignment': [[-200, 100], [200, 100]]}
        east = {'scope': 'east-drain', 'day': '2026-05-15',
                'alignment': [[200, 100], [600, 100]]}
        west_report = self.app.dispatch('check-tree-work-buffer', west)[0]
        east_report = self.app.dispatch('check-tree-work-buffer', east)[0]
        self.assertEqual((west_report['tree_count'], west_report['match_count']), (1, 1))
        self.assertEqual(west_report['trees'], ['willow'])
        self.assertEqual(len(west_report['match_ids']), 2)       # rows retained as evidence
        self.assertEqual((east_report['tree_count'], east_report['match_count']), (1, 1))
        self.assertEqual(east_report['trees'], ['elm'])

    def test_twenty_alternating_reads_meet_the_latency_budget(self):
        # A wide catalog keeps the spatial prefilter honest: only a few circles are
        # near either candidate alignment. Rows arrive across several editions, so
        # the index must combine spatial rows from many generations.
        catalog = [self._entry(f'tree-{index}', f'tree-{index}',
                               [index * 137 - 9000, (index % 7) * 900], 100)
                   for index in range(400)]
        catalog += [self._entry('willow-original', 'willow', [0, 100]),
                    self._entry('willow-copy', 'willow', [0, 100])]
        generation = 0
        for offset in range(0, len(catalog), 150):
            generation = self._publish(f'big-edition-{offset}', catalog[offset:offset + 150], generation)
        west = {'scope': 'east-drain', 'day': '2026-05-15',
                'alignment': [[-300, 100], [300, 100]]}
        east = {'scope': 'east-drain', 'day': '2026-05-15',
                'alignment': [[300, 100], [900, 100]]}
        timings = []
        for turn in range(20):
            request = west if turn % 2 == 0 else east
            started = time.perf_counter()
            report = self.app.dispatch('check-tree-work-buffer', request)[0]
            timings.append((time.perf_counter() - started) * 1000)
            self.assertEqual(report['tree_count'], 1)
        within_budget = sum(duration <= 80.0 for duration in timings)
        self.assertGreaterEqual(within_budget, 19, f'latencies (ms): {timings}')

    def test_spatial_prefilter_matches_a_full_scan_after_scaling(self):
        entries = [self._entry(f'tree-{index}', f'tree-{index}',
                               [index * 50 - 600, index * 25 - 300], 80)
                   for index in range(60)]
        generation = self._publish('spatial-edition', entries, 0)
        points = [[-400, -200], [100, 50], [500, 400]]
        with self.app.storage.connection() as db:
            full = semantics.search(projection.view(db, generation, 'east-drain'),
                                    semantics.query({'scope': 'east-drain', 'day': '2026-05-15',
                                                     'alignment': points}))
            prefiltered = self.app.dispatch('check-tree-work-buffer',
                                            {'scope': 'east-drain', 'day': '2026-05-15',
                                             'alignment': points})[0]
        self.assertEqual(full['trees'], prefiltered['trees'])
        self.assertEqual(full['tree_count'], prefiltered['tree_count'])

    def test_two_candidate_lines_two_originals_plus_one_copy_twenty_reads(self):
        # One work area, two candidate construction lines. The west line only grazes a
        # willow (its original plus one copied sheet); the east line only grazes an elm.
        west_line = [[-200, 100], [200, 100]]
        east_line = [[300, 100], [700, 100]]
        entries = [
            self._entry('willow-original', 'willow', [0, 100]),
            self._entry('willow-copy', 'willow', [0, 100]),
            self._entry('elm-original', 'elm', [500, 100]),
        ]
        self._publish('work-area-edition', entries, 0)
        timings = []
        for turn in range(20):
            line = west_line if turn % 2 == 0 else east_line
            started = time.perf_counter()
            report = self.app.dispatch('check-tree-work-buffer', {
                'scope': 'east-drain', 'day': '2026-05-15', 'alignment': line})[0]
            timings.append((time.perf_counter() - started) * 1000)
            expected_tree = 'willow' if turn % 2 == 0 else 'elm'
            self.assertEqual(report['tree_count'], 1)
            self.assertEqual(report['trees'], [expected_tree])
        # The copied willow sheet is still evidenced on the west line but never doubles
        # the head count, and at least nineteen of twenty reads meet the latency budget.
        west_report = self.app.dispatch('check-tree-work-buffer', {
            'scope': 'east-drain', 'day': '2026-05-15', 'alignment': west_line})[0]
        self.assertEqual(len(west_report['match_ids']), 2)
        self.assertGreaterEqual(sum(ms <= 80.0 for ms in timings), 19)


if __name__ == '__main__':
    unittest.main()
