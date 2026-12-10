from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import locator, workflow
from service.errors import ServiceError
from service.scenario import load_steps, play


class LookupTraceTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = Application(Path(folder.name) / 'lookup.db', workflow.configure, workflow.ACTIONS)
        self.steps = load_steps('fixtures/demo.json')
        self.scope = {'scope': 'east-drain-crew', 'day': '2026-09-02', 'alignment': [[-600, 445], [600, 445]]}['scope']

    def test_explicit_historical_snapshot_keeps_the_old_outcome(self):
        play(self.app, self.steps)
        with self.app.storage.connection() as db:
            response = locator.search(db, {'scope': 'east-drain-crew', 'day': '2026-09-02', 'alignment': [[-600, 445], [600, 445]]} | {'generation': 1})
        self.assertEqual(response['outcome'], 'restriction_coverage_incomplete')

    def test_trace_capture_is_idempotent_after_update(self):
        play(self.app, self.steps)
        repeated = self.app.dispatch('record-tree-work-query', self.steps[5].data)[0]
        self.assertFalse(repeated['created'])
        self.assertEqual(repeated['generation'], 1)

    def test_trace_cannot_capture_an_explicit_historical_generation(self):
        play(self.app, self.steps[:3])
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('record-tree-work-query', {'trace': 'new-trace', 'query': {'scope': 'east-drain-crew', 'day': '2026-09-02', 'alignment': [[-600, 445], [600, 445]]} | {'generation': 1}})
        self.assertEqual(caught.exception.status, 422)

    def test_lookup_window_reports_previous_and_current_outcomes(self):
        play(self.app, self.steps)
        with self.app.storage.connection() as db:
            difference = locator.lookup_window(db, {'query': {'scope': 'east-drain-crew', 'day': '2026-09-02', 'alignment': [[-600, 445], [600, 445]]}, 'from_generation': 1, 'to_generation': 2})
        self.assertEqual((difference['before_outcome'], difference['after_outcome']), ('restriction_coverage_incomplete', 'work_buffer_intersected'))

    def test_review_requires_a_report_from_the_current_generation(self):
        play(self.app, self.steps)
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('review-reading-trace', self.steps[-1].data | {'report': 1})
        self.assertEqual(caught.exception.code, 'review_report_mismatch')

    def test_review_queue_excludes_latest_reviewed_trace(self):
        play(self.app, self.steps[:-1])
        with self.app.storage.connection() as db:
            self.assertTrue(locator.open_traces(db, {'scope': self.scope})['traces'][0]['stale'])
        self.app.dispatch(self.steps[-1].action, self.steps[-1].data)
        with self.app.storage.connection() as db:
            self.assertEqual(locator.open_traces(db, {'scope': self.scope})['traces'], [])
