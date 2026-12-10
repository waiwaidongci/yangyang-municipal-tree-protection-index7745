import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import scout, workflow
from service.errors import ServiceError
from service.scenario import load_steps, play
from tests import FIXTURE_DIRECTORY


SCOPE = 'east-drain-crew'
DAY = '2026-09-02'


def tree_entry(identity, tree, center, revision=1):
    return {'id': identity, 'revision': revision, 'scope': SCOPE, 'kind': 'restriction',
            'tree': tree, 'center': center, 'radius_cm': 100,
            'from': '2026-08-01', 'until': '2026-11-01', 'plan': 'protection sheet'}


# mouth --west(1h, willow)--> site ; mouth --east(1h, elm)--> site ;
# mouth --ridge(3h, no tree)--> site. West alignment grazes the willow at (0,100),
# east the elm at (500,100); the ridge runs well below both circles.
NETWORK = {
    'network': 'drain-mouth', 'scope': SCOPE, 'day': DAY,
    'nodes': ['mouth', 'site'], 'start': 'mouth', 'goal': 'site',
    'edges': [
        {'edge': 'west', 'tail': 'mouth', 'head': 'site', 'hours': 1,
         'alignment': [[-200, 100], [200, 100]]},
        {'edge': 'east', 'tail': 'mouth', 'head': 'site', 'hours': 1,
         'alignment': [[300, 100], [700, 100]]},
        {'edge': 'ridge', 'tail': 'mouth', 'head': 'site', 'hours': 3,
         'alignment': [[-200, -900], [700, -900]]},
    ],
}

REGIMES = {
    'regimes': [
        {'regime': 'red', 'signs': {'mouth': 'red', 'site': 'red'}, 'closed_edges': ['east']},
        {'regime': 'blue', 'signs': {'mouth': 'blue', 'site': 'blue'}, 'closed_edges': ['west']},
    ]
}


class ScoutHarness(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = Application(Path(folder.name) / 'scout.sqlite', workflow.configure,
                               workflow.ACTIONS, workflow.REPLAY_ACTIONS)

    def publish_trees(self, edition, entries, expected):
        self.app.dispatch('stage-tree-protection-drawings',
                          {'edition': edition, 'source': 'scout trees', 'entries': entries})
        return self.app.dispatch('publish-tree-protection-index',
                                 {'edition': edition, 'expected_generation': expected})[0]

    def prepare(self):
        self.publish_trees('trees-1', [
            tree_entry('willow-row', 'willow', [0, 100]),
            tree_entry('elm-row', 'elm', [500, 100]),
        ], 0)
        self.app.dispatch('register-scout-network', NETWORK)
        self.app.dispatch('register-scout-regimes', {'network': 'drain-mouth', **REGIMES})


class NetworkIntakeTests(ScoutHarness):
    def test_network_is_idempotent_and_rejects_changed_contents(self):
        first = self.app.dispatch('register-scout-network', NETWORK)[0]
        second = self.app.dispatch('register-scout-network', NETWORK)[0]
        self.assertEqual((first['created'], second['created']), (True, False))
        with self.assertRaises(ServiceError) as caught:
            # Same network id, structurally valid but a different surveyed day.
            self.app.dispatch('register-scout-network', {**NETWORK, 'day': '2026-09-03'})
        self.assertEqual(caught.exception.code, 'network_conflict')

    def test_regimes_must_name_a_color_for_every_node(self):
        self.app.dispatch('register-scout-network', NETWORK)
        broken = {'network': 'drain-mouth', 'regimes': [
            {'regime': 'red', 'signs': {'mouth': 'red'}, 'closed_edges': []}]}
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('register-scout-regimes', broken)
        self.assertEqual(caught.exception.status, 422)

    def test_unknown_closed_edge_is_rejected(self):
        self.app.dispatch('register-scout-network', NETWORK)
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('register-scout-regimes', {
                'network': 'drain-mouth',
                'regimes': [{'regime': 'red', 'signs': {'mouth': 'red', 'site': 'red'},
                             'closed_edges': ['ghost']}]})
        self.assertEqual(caught.exception.status, 422)


class ScoutOrderTests(ScoutHarness):
    def test_frontier_and_product_example_policy(self):
        self.prepare()
        order = self.app.dispatch('open-scout-order',
                                  {'scout_order': 'order-1', 'network': 'drain-mouth'})[0]
        self.assertTrue(order['feasible'])
        # One person / one hour cannot be honored: near roads need two protectors,
        # the tree-free ridge needs three hours.
        self.assertEqual(order['frontier'], [
            {'people': 0, 'minimum_makespan_hours': 3},
            {'people': 1, 'minimum_makespan_hours': 3},
            {'people': 2, 'minimum_makespan_hours': 1},
        ])
        by_people = {policy['people']: policy for policy in order['policies']}
        self.assertEqual(by_people[0]['decision'],
                         {'mouth|blue': 'ridge', 'mouth|red': 'ridge'})
        self.assertEqual(by_people[2]['decision'],
                         {'mouth|blue': 'east', 'mouth|red': 'west'})
        self.assertEqual(by_people[2]['trees'], ['elm', 'willow'])

    def test_station_reports_overage_when_limits_cannot_both_hold(self):
        self.prepare()
        order = self.app.dispatch('open-scout-order', {
            'scout_order': 'order-2', 'network': 'drain-mouth',
            'people_limit': 1, 'hours_limit': 1})[0]
        selected = order['selected']
        # The ridge uses no extra people but runs two hours over; near roads would
        # need one extra person. Extra people is minimized first.
        self.assertFalse(selected['feasible'])
        self.assertEqual((selected['people'], selected['makespan']), (0, 3))
        self.assertEqual((selected['extra_people'], selected['overtime_hours']), (0, 2))

    def test_feasible_limits_are_honored_without_overage(self):
        self.prepare()
        order = self.app.dispatch('open-scout-order', {
            'scout_order': 'order-3', 'network': 'drain-mouth',
            'people_limit': 2, 'hours_limit': 1})[0]
        selected = order['selected']
        self.assertTrue(selected['feasible'])
        self.assertEqual((selected['people'], selected['makespan']), (2, 1))
        self.assertEqual((selected['extra_people'], selected['overtime_hours']), (0, 0))

    def test_no_policy_is_reported_when_every_edge_can_close(self):
        self.publish_trees('trees-1', [tree_entry('willow-row', 'willow', [0, 100])], 0)
        self.app.dispatch('register-scout-network', NETWORK)
        self.app.dispatch('register-scout-regimes', {'network': 'drain-mouth', 'regimes': [
            {'regime': 'shut', 'signs': {'mouth': 'red', 'site': 'red'},
             'closed_edges': ['west', 'east', 'ridge']}]})
        order = self.app.dispatch('open-scout-order',
                                  {'scout_order': 'blocked', 'network': 'drain-mouth'})[0]
        self.assertFalse(order['feasible'])
        self.assertEqual(order['reason'], 'no_policy_reaches_goal_under_every_regime')

    def test_order_requires_regimes_and_a_published_generation(self):
        bare = {
            'network': 'bare', 'scope': SCOPE, 'day': DAY,
            'nodes': ['mouth', 'site'], 'start': 'mouth', 'goal': 'site',
            'edges': [{'edge': 'only', 'tail': 'mouth', 'head': 'site', 'hours': 1,
                       'alignment': [[0, 0], [1, 0]]}]}
        self.app.dispatch('register-scout-network', bare)
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('open-scout-order',
                              {'scout_order': 'bare-order', 'network': 'bare'})
        self.assertEqual(caught.exception.code, 'no_publication')
        self.publish_trees('bare-trees', [tree_entry('willow-row', 'willow', [0, 0])], 0)
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('open-scout-order',
                              {'scout_order': 'bare-order', 'network': 'bare'})
        self.assertEqual(caught.exception.code, 'regimes_missing')

    def test_frontier_marks_null_when_the_person_ceiling_cannot_reach_the_site(self):
        # Every open edge grazes a tree, so no zero-person route exists.
        network = {
            'network': 'treed', 'scope': SCOPE, 'day': DAY,
            'nodes': ['mouth', 'site'], 'start': 'mouth', 'goal': 'site',
            'edges': [{'edge': 'only', 'tail': 'mouth', 'head': 'site', 'hours': 2,
                       'alignment': [[-200, 100], [200, 100]]}]}
        self.publish_trees('trees-1', [tree_entry('willow-row', 'willow', [0, 100])], 0)
        self.app.dispatch('register-scout-network', network)
        self.app.dispatch('register-scout-regimes', {'network': 'treed', 'regimes': [
            {'regime': 'wet', 'signs': {'mouth': 'red', 'site': 'red'}, 'closed_edges': []}]})
        order = self.app.dispatch('open-scout-order',
                                  {'scout_order': 'treed-order', 'network': 'treed'})[0]
        self.assertTrue(order['feasible'])
        self.assertEqual(order['frontier'], [
            {'people': 0, 'minimum_makespan_hours': None},
            {'people': 1, 'minimum_makespan_hours': 2}])


class TicketLedgerTests(ScoutHarness):
    def open(self, order_id='order-ledger', **limits):
        self.prepare()
        payload = {'scout_order': order_id, 'network': 'drain-mouth'}
        payload.update(limits)
        self.app.dispatch('open-scout-order', payload)

    def test_red_plate_takes_west_and_records_one_protector(self):
        self.open(people_limit=2, hours_limit=1)
        ticket = self.app.dispatch('submit-scout-ticket', {
            'scout_order': 'order-ledger', 'edge': 'west',
            'departure_color': 'red', 'arrival_color': 'red'})[0]
        self.assertEqual((ticket['sequence'], ticket['edge'], ticket['hours']), (1, 'west', 1))
        self.assertEqual(ticket['trees'], ['willow'])
        self.assertEqual(ticket['promised_makespan_hours'], 1)
        self.assertEqual(ticket['remaining_regimes'], ['red'])
        self.assertEqual(ticket['status'], 'arrived')

    def test_blue_plate_cannot_take_west_under_its_regime(self):
        self.open(people_limit=2, hours_limit=1)
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('submit-scout-ticket', {
                'scout_order': 'order-ledger', 'edge': 'west',
                'departure_color': 'blue', 'arrival_color': 'blue'})
        self.assertEqual(caught.exception.code, 'edge_closed')

    def test_policy_directs_a_single_edge_for_a_given_history(self):
        self.open(people_limit=2, hours_limit=1)
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('submit-scout-ticket', {
                'scout_order': 'order-ledger', 'edge': 'ridge',
                'departure_color': 'red', 'arrival_color': 'red'})
        self.assertEqual(caught.exception.code, 'policy_violation')

    def test_ticket_readback_returns_walked_segment_and_promised_time(self):
        self.open(people_limit=2, hours_limit=1)
        self.app.dispatch('submit-scout-ticket', {
            'scout_order': 'order-ledger', 'edge': 'east',
            'departure_color': 'blue', 'arrival_color': 'blue'})
        readback = self.app.dispatch('read-scout-ticket', {
            'scout_order': 'order-ledger', 'sequence': 1})[0]
        self.assertEqual((readback['edge'], readback['trees']), ('east', ['elm']))
        self.assertEqual(readback['promised_makespan_hours'], 1)

    def test_missing_ticket_and_order_return_not_found(self):
        self.open(people_limit=2, hours_limit=1)
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('read-scout-ticket',
                              {'scout_order': 'order-ledger', 'sequence': 9})
        self.assertEqual(caught.exception.code, 'ticket_missing')
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('read-scout-order', {'scout_order': 'no-such-order'})
        self.assertEqual(caught.exception.code, 'order_missing')

    def test_retrying_the_same_ticket_does_not_double_book(self):
        self.open(people_limit=2, hours_limit=1)
        request = {'scout_order': 'order-ledger', 'edge': 'west',
                   'departure_color': 'red', 'arrival_color': 'red'}
        first = self.app.dispatch('submit-scout-ticket', request, 'ticket-key-1')[0]
        # An idempotent replay returns the stored ticket and records no extra hours.
        replay = self.app.dispatch('submit-scout-ticket', request, 'ticket-key-1')[0]
        self.assertEqual(replay, first)
        order = self.app.dispatch('read-scout-order',
                                  {'scout_order': 'order-ledger'})[0]
        self.assertEqual(len(order['tickets']), 1)
        self.assertEqual(sum(ticket['hours'] for ticket in order['tickets']), 1)
        self.assertEqual(first['sequence'], 1)
        # Without an idempotency key the duplicate write is still refused rather than
        # opening a second sequence, so hours can never be double counted.
        with self.assertRaises(ServiceError) as caught:
            self.app.dispatch('submit-scout-ticket', request)
        self.assertEqual(caught.exception.code, 'order_complete')


class MultiHopTicketTests(ScoutHarness):
    def build_fork_network(self):
        # Plate moves AFTER the fork: at the mouth every regime shows the same green
        # color, so the mouth cannot pick the near road; the junction plate splits.
        network = {
            'network': 'fork', 'scope': SCOPE, 'day': DAY,
            'nodes': ['mouth', 'junction', 'site'], 'start': 'mouth', 'goal': 'site',
            'edges': [
                {'edge': 'approach', 'tail': 'mouth', 'head': 'junction', 'hours': 1,
                 'alignment': [[0, -900], [0, -800]]},
                {'edge': 'west', 'tail': 'junction', 'head': 'site', 'hours': 1,
                 'alignment': [[-200, 100], [200, 100]]},
                {'edge': 'east', 'tail': 'junction', 'head': 'site', 'hours': 1,
                 'alignment': [[300, 100], [700, 100]]},
                {'edge': 'ridge', 'tail': 'junction', 'head': 'site', 'hours': 3,
                 'alignment': [[-200, -900], [700, -900]]},
            ],
        }
        self.publish_trees('trees-1', [
            tree_entry('willow-row', 'willow', [0, 100]),
            tree_entry('elm-row', 'elm', [500, 100]),
        ], 0)
        self.app.dispatch('register-scout-network', network)
        self.app.dispatch('register-scout-regimes', {'network': 'fork', 'regimes': [
            {'regime': 'red', 'signs': {'mouth': 'green', 'junction': 'red', 'site': 'red'},
             'closed_edges': ['east']},
            {'regime': 'blue', 'signs': {'mouth': 'green', 'junction': 'blue', 'site': 'blue'},
             'closed_edges': ['west']},
        ]})
        return network

    def test_mouth_cannot_choose_before_the_plate_is_read(self):
        self.build_fork_network()
        order = self.app.dispatch('open-scout-order', {
            'scout_order': 'fork-order', 'network': 'fork',
            'people_limit': 2, 'hours_limit': 2})[0]
        # The only mouth decision is the common approach; near-road colors are read
        # at the junction, one edge later.
        self.assertEqual(order['selected']['decision'].get('mouth|green'), 'approach')
        first = self.app.dispatch('submit-scout-ticket', {
            'scout_order': 'fork-order', 'edge': 'approach',
            'departure_color': 'green', 'arrival_color': 'red'})[0]
        self.assertEqual(first['remaining_regimes'], ['red'])
        second = self.app.dispatch('submit-scout-ticket', {
            'scout_order': 'fork-order', 'edge': 'west', 'arrival_color': 'red'})[0]
        self.assertEqual((second['sequence'], second['trees']), (2, ['willow']))
        self.assertEqual(second['status'], 'arrived')

    def test_revisiting_a_node_is_refused(self):
        self.build_fork_network()
        self.app.dispatch('open-scout-order',
                          {'scout_order': 'fork-order', 'network': 'fork'})
        self.app.dispatch('submit-scout-ticket', {
            'scout_order': 'fork-order', 'edge': 'approach',
            'departure_color': 'green', 'arrival_color': 'blue'})
        with self.assertRaises(ServiceError) as caught:
            # No edge leads back to the mouth in this network; emulate the guard via
            # a wrong-tail edge to prove the tail/current-node check is enforced.
            self.app.dispatch('submit-scout-ticket', {
                'scout_order': 'fork-order', 'edge': 'approach', 'arrival_color': 'blue'})
        self.assertEqual(caught.exception.code, 'edge_tail_mismatch')


class CorrectionTests(ScoutHarness):
    def test_late_correction_keeps_signed_trees_and_replans_the_remainder(self):
        # Two-hop route: approach carries the willow; the final west edge initially
        # grazes the elm as well. A correction removes the elm from the remainder.
        network = {
            'network': 'two-stage', 'scope': SCOPE, 'day': DAY,
            'nodes': ['mouth', 'junction', 'site'], 'start': 'mouth', 'goal': 'site',
            'edges': [
                {'edge': 'approach', 'tail': 'mouth', 'head': 'junction', 'hours': 1,
                 'alignment': [[-200, 100], [200, 100]]},
                {'edge': 'west', 'tail': 'junction', 'head': 'site', 'hours': 2,
                 'alignment': [[300, 100], [700, 100]]},
            ],
        }
        self.publish_trees('trees-1', [
            tree_entry('willow-row', 'willow', [0, 100]),
            tree_entry('elm-row', 'elm', [500, 100]),
        ], 0)
        self.app.dispatch('register-scout-network', network)
        self.app.dispatch('register-scout-regimes', {'network': 'two-stage', 'regimes': [
            {'regime': 'only', 'signs': {'mouth': 'red', 'junction': 'red', 'site': 'red'},
             'closed_edges': []}]})
        self.app.dispatch('open-scout-order',
                          {'scout_order': 'cs-order', 'network': 'two-stage'})
        first = self.app.dispatch('submit-scout-ticket', {
            'scout_order': 'cs-order', 'edge': 'approach',
            'departure_color': 'red', 'arrival_color': 'red'})[0]
        self.assertEqual(first['trees'], ['willow'])
        # A later sheet withdraws the elm circle on a new publication generation.
        self.publish_trees('trees-2', [
            {'id': 'elm-row', 'revision': 2, 'operation': 'withdraw'},
        ], 1)
        correction = self.app.dispatch('correct-scout-order', {
            'scout_order': 'cs-order', 'generation': 2})[0]
        self.assertTrue(correction['feasible'])
        self.assertEqual(correction['committed_trees'], ['willow'])
        # Whole-trip accounting: one committed protector plus the remaining slowest time.
        self.assertEqual(correction['elapsed_hours'], 1)
        self.assertEqual(correction['slowest_trip_hours'], 3)
        # The already-issued ticket still reads back the trees and time signed then.
        readback = self.app.dispatch('read-scout-ticket', {
            'scout_order': 'cs-order', 'sequence': 1})[0]
        self.assertEqual(readback['trees'], ['willow'])
        self.assertEqual(readback['promised_makespan_hours'], 3)
        order = self.app.dispatch('read-scout-order', {'scout_order': 'cs-order'})[0]
        self.assertEqual(order['corrections'][0]['generation'], 2)

    def test_repeated_correction_against_same_state_is_idempotent(self):
        self.prepare()
        self.app.dispatch('open-scout-order', {
            'scout_order': 'idem-order', 'network': 'drain-mouth',
            'people_limit': 2, 'hours_limit': 1})
        self.app.dispatch('submit-scout-ticket', {
            'scout_order': 'idem-order', 'edge': 'west',
            'departure_color': 'red', 'arrival_color': 'red'}, 'idem-ticket')
        request = {'scout_order': 'idem-order', 'generation': 1}
        first = self.app.dispatch('correct-scout-order', request)[0]
        second = self.app.dispatch('correct-scout-order', request)[0]
        self.assertFalse(first['replayed'])
        self.assertTrue(second['replayed'])
        self.assertEqual(first['number'], second['number'])
        order = self.app.dispatch('read-scout-order', {'scout_order': 'idem-order'})[0]
        self.assertEqual(len(order['corrections']), 1)

    def test_ticket_and_correction_race_linearizes_without_duplicate_hours(self):
        self.prepare()
        self.app.dispatch('open-scout-order', {
            'scout_order': 'race-order', 'network': 'drain-mouth',
            'people_limit': 2, 'hours_limit': 1})
        ticket_request = {'scout_order': 'race-order', 'edge': 'west',
                          'departure_color': 'red', 'arrival_color': 'red'}
        correction_request = {'scout_order': 'race-order', 'generation': 1}
        calls = [
            ('submit-scout-ticket', ticket_request, 'race-ticket'),
            ('correct-scout-order', correction_request, None),
            ('submit-scout-ticket', ticket_request, 'race-ticket'),
            ('correct-scout-order', correction_request, None),
            ('submit-scout-ticket', ticket_request, 'race-ticket'),
        ]
        with ThreadPoolExecutor(max_workers=5) as pool:
            outcomes = list(pool.map(lambda call: self._attempt(call), calls * 2))
        # Exactly one ticket row exists regardless of interleaving or retries.
        order = self.app.dispatch('read-scout-order', {'scout_order': 'race-order'})[0]
        self.assertEqual(len(order['tickets']), 1)
        self.assertEqual(sum(ticket['hours'] for ticket in order['tickets']), 1)
        # Every request either committed once or conflicted; none raised unexpectedly.
        self.assertTrue(all(ok for ok, _ in outcomes))
        # The idempotent replays all read back the same single ticket.
        readback = self.app.dispatch('read-scout-ticket', {
            'scout_order': 'race-order', 'sequence': 1})[0]
        self.assertEqual((readback['edge'], readback['hours']), ('west', 1))

    def _attempt(self, call):
        action, payload, key = call
        try:
            self.app.dispatch(action, payload, key)
            return True, None
        except ServiceError as exc:
            return True, exc.code


class ScoutFixtureTests(ScoutHarness):
    def test_documented_fixture_plays_through_the_scenario_runner(self):
        result = play(self.app, load_steps(FIXTURE_DIRECTORY / 'scout-order.json'))
        self.assertEqual(result['passed'], 7)
        order = self.app.dispatch('read-scout-order',
                                  {'scout_order': 'drain-order'})[0]
        # One person / one hour cannot be honored; the ridge avoids extra people and
        # runs two hours over, matching the foreman's worked example.
        selected = next(policy for policy in order['policies']
                        if policy['decision'] == order['decision'])
        self.assertEqual(order['decision'],
                         {'mouth|blue': 'ridge', 'mouth|red': 'ridge'})
        self.assertEqual(selected['people'], 0)


class SolverTests(unittest.TestCase):
    def test_policies_are_deterministic_and_acyclic_across_regimes(self):
        edges = [
            {'edge': 'a', 'tail': 's', 'head': 'm', 'hours': 1, 'alignment': [[0, 0], [1, 0]]},
            {'edge': 'b', 'tail': 'm', 'head': 'g', 'hours': 1, 'alignment': [[1, 0], [2, 0]]},
            {'edge': 'c', 'tail': 's', 'head': 'g', 'hours': 4, 'alignment': [[0, 1], [2, 1]]},
        ]
        regimes = {
            'r1': {'regime': 'r1', 'colors': {'s': 'x', 'm': 'p', 'g': 'p'}, 'closed': set()},
            'r2': {'regime': 'r2', 'colors': {'s': 'x', 'm': 'q', 'g': 'q'}, 'closed': {'b'}},
        }
        policies = scout.solve_policies(edges, regimes, {'a': [], 'b': [], 'c': []}, 's', 'g')
        # Every returned policy must reach g under each regime without a repeated node.
        for policy in policies:
            for regime, route in policy['routes'].items():
                nodes = ['s']
                current = 's'
                for edge_id in route:
                    edge = next(item for item in edges if item['edge'] == edge_id)
                    self.assertEqual(edge['tail'], current)
                    self.assertNotIn(edge['head'], nodes)
                    nodes.append(edge['head'])
                    current = edge['head']
                self.assertEqual(current, 'g')


if __name__ == '__main__':
    unittest.main()
