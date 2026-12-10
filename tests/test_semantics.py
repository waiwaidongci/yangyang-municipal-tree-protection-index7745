from fractions import Fraction
import unittest

from service.domain import semantics


def buffer(identity, **values):
    row = {'id': identity, 'scope': 'east-drain', 'tree': 'oak-4', 'kind': 'register', 'center': [0, 0],
           'radius_cm': 100, 'from': '2026-05-01', 'until': '2026-06-01', 'plan': 'East Drain section 47'}
    return dict(semantics.clean(row | values), id=identity)


class TreeGeometry(unittest.TestCase):
    def test_off_center_circle_needs_additional_radius_to_cover_registry(self):
        required = buffer('register')
        actual = buffer('drawing', kind='restriction', center=[3, 4], radius_cm=104)
        self.assertFalse(semantics.radius_covers(required, actual))
        self.assertTrue(semantics.radius_covers(required, dict(actual, radius_cm=105)))

    def test_exact_segment_projection_retains_fraction(self):
        self.assertEqual(semantics.distance_sq([0, 1], [0, 0], [1, 1]), Fraction(1, 2))

    def test_missing_restriction_localizes_uncovered_date_interval(self):
        actual = buffer('drawing', kind='restriction', **{'from': '2026-05-13'})
        _, findings = semantics.diagnose([buffer('register'), actual])
        self.assertEqual([(row['from'], row['until']) for row in findings], [('2026-05-01', '2026-05-13')])

    def test_tangent_work_alignment_counts_as_intersection(self):
        query = semantics.query({'scope': 'east-drain', 'day': '2026-05-15', 'alignment': [[-150, 100], [150, 100]]})
        report = semantics.search([buffer('register'), buffer('drawing', kind='restriction')], query)
        self.assertEqual(report['matches'][0]['affected_segments'], [1])
        self.assertEqual(report['outcome'], 'work_buffer_intersected')

    def test_no_protection_carries_past_the_last_enforced_day(self):
        query = semantics.query({'scope': 'east-drain', 'day': '2026-06-01', 'alignment': [[0, 100], [15, 100]]})
        report = semantics.search([buffer('register'), buffer('drawing', kind='restriction')], query)
        self.assertEqual(report['outcome'], 'work_alignment_outside_active_buffers')

    def test_two_different_registry_centers_require_source_review(self):
        reports = semantics.diagnose([buffer('one'), buffer('two', center=[30, 30])])[1]
        self.assertEqual(reports[0]['suspected_cause'], 'register_perimeters_conflict')
