"""Scout orders for one-way road networks whose passability depends on water signs.

The foreman brings a directed road network from the drain mouth (start) to the work
site (goal). Every edge carries a surveyed alignment and a work-time cost. At each
junction the crew reads a local water-level plate; which water regime holds today is
unknown until signs are observed. A scout order is a deterministic policy: at a
junction, given the plate colors seen so far, it always names the same next open edge,
and under every declared regime the crew reaches the goal without revisiting a node.

Trees touched by an edge are those whose protection circle (the circles active on the
order day, from the published tree-protection index) grazes the edge alignment;
tangent contact counts. The protectors required for an order are one per distinct tree
number appearing on any edge the policy may use, regardless of how many regimes use it.
"""
import json

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import intake, projection, semantics

# Keep exhaustive belief-state search bounded; inputs beyond these are rejected.
MAX_NODES = 24
MAX_EDGES = 64
MAX_REGIMES = 12
MAX_SCOUT_POINTS = 24


# --------------------------------------------------------------------------- #
# Validation and durable intake
# --------------------------------------------------------------------------- #

def _name(value, field):
    return intake.identifier(value, field)


def _hours(value, field):
    return intake.integer(value, field, 1, 100000)


def _node_list(value):
    if not isinstance(value, list) or not 2 <= len(value) <= MAX_NODES:
        raise ValueError(f'nodes must contain 2–{MAX_NODES} identifiers')
    nodes = [_name(item, 'node') for item in value]
    if len(set(nodes)) != len(nodes):
        raise ValueError('nodes must be unique')
    return nodes


def _edge_list(value, nodes):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_EDGES:
        raise ValueError(f'edges must contain 1–{MAX_EDGES} entries')
    known = set(nodes)
    edges = []
    keys = set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError('each edge must be an object')
        tail = _name(item.get('tail'), 'edge tail')
        head = _name(item.get('head'), 'edge head')
        if tail not in known or head not in known:
            raise ValueError('edge endpoints must reference declared nodes')
        edge_id = _name(item.get('edge'), 'edge')
        if edge_id in keys:
            raise ValueError('duplicate edge identifier')
        keys.add(edge_id)
        points = semantics.alignment_points(item.get('alignment'))
        if len(points) > MAX_SCOUT_POINTS:
            raise ValueError(f'edge alignment allows at most {MAX_SCOUT_POINTS} points')
        edges.append({'edge': edge_id, 'tail': tail, 'head': head,
                      'hours': _hours(item.get('hours'), 'hours'), 'alignment': points})
    return edges


def _regimes(value, nodes, edges):
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_REGIMES:
        raise ValueError(f'regimes must contain 1–{MAX_REGIMES} regimes')
    known_nodes, known_edges = set(nodes), {edge['edge'] for edge in edges}
    regimes = []
    seen = set()
    for item in value:
        if not isinstance(item, dict):
            raise ValueError('each regime must be an object')
        regime = _name(item.get('regime'), 'regime')
        if regime in seen:
            raise ValueError('regime names must be unique')
        seen.add(regime)
        signs = item.get('signs')
        if not isinstance(signs, dict) or set(signs) != known_nodes:
            raise ValueError('each regime must name a plate color for every node')
        colors = {node: _name(signs[node], 'plate color') for node in nodes}
        closed = item.get('closed_edges', [])
        if not isinstance(closed, list):
            raise ValueError('closed_edges must be a list')
        closed_set = {_name(edge_id, 'closed edge') for edge_id in closed}
        unknown = closed_set - known_edges
        if unknown:
            raise ValueError(f'closed edge is not part of the network: {sorted(unknown)[0]}')
        regimes.append({'regime': regime, 'colors': colors, 'closed': sorted(closed_set)})
    return regimes


def setup(db):
    db.execute('''CREATE TABLE IF NOT EXISTS scout_network(
        network TEXT PRIMARY KEY, scope TEXT NOT NULL, start_node TEXT NOT NULL, goal_node TEXT NOT NULL,
        nodes TEXT NOT NULL, edges TEXT NOT NULL, day TEXT NOT NULL, digest TEXT NOT NULL
    ) WITHOUT ROWID''')
    db.execute('''CREATE TABLE IF NOT EXISTS scout_regime(
        network TEXT NOT NULL REFERENCES scout_network(network), regime TEXT NOT NULL,
        colors TEXT NOT NULL, closed TEXT NOT NULL, PRIMARY KEY(network,regime)
    ) WITHOUT ROWID''')
    db.execute('''CREATE TABLE IF NOT EXISTS scout_order(
        scout_order TEXT PRIMARY KEY, network TEXT NOT NULL, generation INTEGER NOT NULL,
        day TEXT NOT NULL, frontier TEXT NOT NULL, decision TEXT NOT NULL, policies TEXT NOT NULL,
        edge_trees TEXT NOT NULL, selected TEXT NOT NULL, status TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    ) WITHOUT ROWID''')
    db.execute('''CREATE TABLE IF NOT EXISTS scout_ticket(
        scout_order TEXT NOT NULL REFERENCES scout_order(scout_order), sequence INTEGER NOT NULL,
        edge TEXT NOT NULL, tail TEXT NOT NULL, head TEXT NOT NULL, departure_color TEXT,
        arrival_color TEXT NOT NULL, hours INTEGER NOT NULL, trees TEXT NOT NULL,
        promised_makespan INTEGER NOT NULL, recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(scout_order,sequence)
    ) WITHOUT ROWID''')
    db.execute('''CREATE TABLE IF NOT EXISTS scout_correction(
        scout_order TEXT NOT NULL REFERENCES scout_order(scout_order), number INTEGER NOT NULL,
        generation INTEGER NOT NULL, remaining_regimes TEXT NOT NULL, decision TEXT NOT NULL,
        policies TEXT NOT NULL, edge_trees TEXT NOT NULL, recorded_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(scout_order,number)
    ) WITHOUT ROWID''')


def load_network(db, network):
    row = db.execute('SELECT * FROM scout_network WHERE network=?', (network,)).fetchone()
    if row is None:
        raise ServiceError(404, 'network_missing', 'Scout network was not found')
    return row


def _load_regimes(db, network):
    rows = db.execute('SELECT * FROM scout_regime WHERE network=? ORDER BY regime', (network,)).fetchall()
    return [{'regime': row['regime'], 'colors': json.loads(row['colors']),
             'closed': set(json.loads(row['closed']))} for row in rows]


def register_network(db, data):
    network = _name(data.get('network'), 'network')
    scope = _name(data.get('scope'), 'scope')
    nodes = _node_list(data.get('nodes'))
    start = _name(data.get('start'), 'start')
    goal = _name(data.get('goal'), 'goal')
    if start not in nodes or goal not in nodes or start == goal:
        raise ValueError('start and goal must be distinct declared nodes')
    edges = _edge_list(data.get('edges'), nodes)
    day = intake.calendar(data.get('day'), 'day').isoformat()
    digest = payload_hash({'scope': scope, 'nodes': nodes, 'start': start, 'goal': goal,
                           'edges': edges, 'day': day})
    former = db.execute('SELECT digest FROM scout_network WHERE network=?', (network,)).fetchone()
    if former:
        if former['digest'] != digest:
            raise ServiceError(409, 'network_conflict', 'Network already identifies other contents')
        return {'network': network, 'nodes': len(nodes), 'edges': len(edges), 'created': False}
    db.execute('INSERT INTO scout_network(network,scope,start_node,goal_node,nodes,edges,day,digest) '
               'VALUES(?,?,?,?,?,?,?,?)',
               (network, scope, start, goal, encode(nodes), encode(edges), day, digest))
    return {'network': network, 'nodes': len(nodes), 'edges': len(edges), 'created': True}


def register_regimes(db, data):
    network = _name(data.get('network'), 'network')
    network_row = load_network(db, network)
    nodes = json.loads(network_row['nodes'])
    edges = json.loads(network_row['edges'])
    regimes = _regimes(data.get('regimes'), nodes, edges)
    existing = {row['regime'] for row in db.execute(
        'SELECT regime FROM scout_regime WHERE network=?', (network,)).fetchall()}
    if existing and existing != {item['regime'] for item in regimes}:
        raise ServiceError(409, 'regime_conflict', 'Regime set for this network is already fixed')
    written = 0
    for item in regimes:
        cursor = db.execute('''INSERT OR IGNORE INTO scout_regime(network,regime,colors,closed)
            VALUES(?,?,?,?)''', (network, item['regime'], encode(item['colors']),
                                 encode(sorted(item['closed']))))
        written += cursor.rowcount
    return {'network': network, 'regimes': len(regimes), 'created': written}


def describe_network(db, data):
    network = _name(data.get('network'), 'network')
    network_row = load_network(db, network)
    return {'network': network, 'scope': network_row['scope'], 'start': network_row['start_node'],
            'goal': network_row['goal_node'], 'day': network_row['day'],
            'nodes': json.loads(network_row['nodes']), 'edges': json.loads(network_row['edges']),
            'regimes': [{'regime': item['regime'], 'closed': sorted(item['closed']),
                         'colors': item['colors']} for item in _load_regimes(db, network)]}


# --------------------------------------------------------------------------- #
# Belief-state policy synthesis
# --------------------------------------------------------------------------- #

def _edge_trees(db, generation, scope, edges, day):
    restrictions = projection.view(db, generation, scope)
    result = {}
    for edge in edges:
        grazed = semantics.trees_along(restrictions, edge['alignment'], day)
        result[edge['edge']] = sorted(grazed)
    return result


def _dominates(left, right):
    """True when policy left is no worse on both costs and strictly better on one."""
    return left[0] <= right[0] and left[1] <= right[1] and left != right


def _prune(options):
    kept = []
    for option in sorted(options, key=lambda item: (item['people'], item['makespan'])):
        cost = (option['people'], option['makespan'])
        if not any(_dominates((other['people'], other['makespan']), cost) for other in kept):
            kept = [other for other in kept
                    if not _dominates(cost, (other['people'], other['makespan']))]
            kept.append(option)
    return kept


def solve_policies(edges, regimes, edge_trees, start, goal):
    """Enumerate Pareto-minimal deterministic policies.

    A state is (node, belief, visited). `belief` is the set of still-possible regimes
    after the plate colors read along the way. At a node regimes split by their local
    color; within each color group one chosen edge must be open and acyclic for every
    regime in the group. Search is exhaustive and memoized, so identical histories
    always converge on the same next edge.
    """
    by_tail = {}
    for edge in edges:
        by_tail.setdefault(edge['tail'], []).append(edge)
    memo = {}

    def search(node, belief, visited):
        if node == goal:
            return [{'people': 0, 'makespan': 0, 'routes': {r: [] for r in belief},
                     'trees': frozenset(), 'decision': {}}]
        key = (node, frozenset(belief), frozenset(visited))
        if key in memo:
            return memo[key]
        groups = {}
        for regime in sorted(belief):
            color = regimes[regime]['colors'][node]
            groups.setdefault(color, []).append(regime)
        options = []
        for color, group in sorted(groups.items()):
            group_set = frozenset(group)
            branch = []
            for edge in by_tail.get(node, ()):
                if edge['head'] in visited:
                    continue
                if any(edge['edge'] in regimes[r]['closed'] for r in group):
                    continue
                continuations = search(edge['head'], group_set, visited | {edge['head']})
                for cont in continuations:
                    branch.append({
                        'edge_id': edge['edge'], 'trees': frozenset(edge_trees[edge['edge']]),
                        'hours': edge['hours'], 'color': color, 'regimes': sorted(group_set),
                        'next': cont,
                    })
            if not branch:
                memo[key] = []
                return []
            options.append(branch)

        combined = [{'people': 0, 'makespan': 0, 'routes': {r: [] for r in belief},
                     'trees': frozenset(), 'decision': {}, 'branches': []}]
        for branch in options:
            grown = []
            for base in combined:
                for choice in branch:
                    cont = choice['next']
                    routes = dict(base['routes'])
                    for regime in choice['regimes']:
                        routes[regime] = [choice['edge_id']] + cont['routes'][regime]
                    grown.append({
                        'people': 0,
                        'makespan': max(base['makespan'], choice['hours'] + cont['makespan']),
                        'routes': routes,
                        'trees': base['trees'] | choice['trees'] | cont['trees'],
                        'decision': {**base['decision'], **cont['decision'],
                                     (node, choice['color']): choice['edge_id']},
                        'branches': [],
                    })
            combined = grown
        for option in combined:
            option['people'] = len(option['trees'])
        memo[key] = _prune(combined)
        return memo[key]

    return search(start, frozenset(regimes), frozenset({start}))


def _serialize_policy(policy):
    return {'people': policy['people'], 'makespan': policy['makespan'],
            'trees': sorted(policy['trees']), 'routes': policy['routes'],
            'decision': {f'{node}|{color}': edge for (node, color), edge in
                         sorted(policy['decision'].items())}}


def _decision_map(policy_or_serialized):
    """Normalize a decision (tuple or string keys) to the stored node|color form."""
    decision = policy_or_serialized['decision']
    mapped = {}
    for key, edge in decision.items():
        mapped[key if isinstance(key, str) else f'{key[0]}|{key[1]}'] = edge
    return mapped


def _frontier(policies):
    """For each protector head count, the smallest achievable worst-case hours."""
    best = {}
    for policy in policies:
        best[policy['people']] = min(best.get(policy['people'], policy['makespan']),
                                     policy['makespan'])
    table = []
    if best:
        ceiling = max(best)
        running = None
        for people in range(0, ceiling + 1):
            if people in best:
                running = best[people] if running is None else min(running, best[people])
            table.append({'people': people, 'minimum_makespan_hours': running})
    return table


# --------------------------------------------------------------------------- #
# Orders
# --------------------------------------------------------------------------- #

def _select_policy(policies, people_limit=None, hours_limit=None):
    """Pick the policy honoring both limits, else the lexicographically cheapest overage."""
    feasible = [p for p in policies
                if (people_limit is None or p['people'] <= people_limit)
                and (hours_limit is None or p['makespan'] <= hours_limit)]
    if feasible:
        policy = min(feasible, key=lambda p: (p['people'], p['makespan']))
        return policy, {'feasible': True, 'extra_people': 0, 'overtime_hours': 0}
    if people_limit is None and hours_limit is None:
        return None, None
    scored = []
    for policy in policies:
        extra = max(0, policy['people'] - people_limit) if people_limit is not None else 0
        overtime = max(0, policy['makespan'] - hours_limit) if hours_limit is not None else 0
        scored.append((extra, overtime, policy))
    extra, overtime, policy = min(scored, key=lambda item: (item[0], item[1]))
    return policy, {'feasible': False, 'extra_people': extra, 'overtime_hours': overtime}


def open_order(db, data):
    order_id = _name(data.get('scout_order'), 'scout_order')
    if db.execute('SELECT 1 FROM scout_order WHERE scout_order=?', (order_id,)).fetchone():
        raise ServiceError(409, 'order_exists', 'Scout order already exists')
    network = _name(data.get('network'), 'network')
    network_row = load_network(db, network)
    generation = projection.generation(db, data.get('generation'))
    if generation < 1:
        raise ServiceError(409, 'no_publication',
                           'Publish a tree-protection generation before opening a scout order')
    edges = json.loads(network_row['edges'])
    regimes_list = _load_regimes(db, network)
    if not regimes_list:
        raise ServiceError(409, 'regimes_missing',
                           'Register at least one water regime before opening a scout order')
    regimes = {item['regime']: item for item in regimes_list}
    edge_trees = _edge_trees(db, generation, network_row['scope'], edges, network_row['day'])
    policies = solve_policies(edges, regimes, edge_trees,
                              network_row['start_node'], network_row['goal_node'])
    if not policies:
        return {'scout_order': order_id, 'network': network, 'feasible': False,
                'people_limit': intake.integer(data['people_limit'], 'people_limit', 0)
                if data.get('people_limit') is not None else None,
                'hours_limit': intake.integer(data['hours_limit'], 'hours_limit', 0)
                if data.get('hours_limit') is not None else None,
                'reason': 'no_policy_reaches_goal_under_every_regime'}
    people_limit = data.get('people_limit')
    hours_limit = data.get('hours_limit')
    if people_limit is not None:
        people_limit = intake.integer(people_limit, 'people_limit', 0)
    if hours_limit is not None:
        hours_limit = intake.integer(hours_limit, 'hours_limit', 0)
    chosen, selection = _select_policy(policies, people_limit, hours_limit)
    payload = {
        'scout_order': order_id, 'network': network, 'generation': generation,
        'day': network_row['day'], 'feasible': True, 'status': 'open',
        'frontier': _frontier(policies),
        'edge_trees': edge_trees,
        'policies': [_serialize_policy(policy) for policy in policies],
        'selected': {**_serialize_policy(chosen), **selection,
                      'people_limit': people_limit, 'hours_limit': hours_limit},
        'regimes': sorted(regimes),
    }
    db.execute('''INSERT INTO scout_order
        (scout_order,network,generation,day,frontier,decision,policies,edge_trees,selected,status)
        VALUES(?,?,?,?,?,?,?,?,?,?)''',
               (order_id, network, generation, network_row['day'], encode(payload['frontier']),
                encode(_serialize_policy(chosen)['decision']), encode(payload['policies']),
                encode(edge_trees), encode(payload['selected']), 'open'))
    return payload


def _order_record(db, order_id):
    row = db.execute('SELECT * FROM scout_order WHERE scout_order=?', (order_id,)).fetchone()
    if row is None:
        raise ServiceError(404, 'order_missing', 'Scout order was not found')
    return row


def read_order(db, data):
    order_id = _name(data.get('scout_order'), 'scout_order')
    row = _order_record(db, order_id)
    tickets = [dict(item, trees=json.loads(item['trees'])) for item in db.execute(
        'SELECT sequence,edge,tail,head,departure_color,arrival_color,hours,trees,promised_makespan '
        'FROM scout_ticket WHERE scout_order=? ORDER BY sequence', (order_id,)).fetchall()]
    corrections = [dict(number=item['number'], generation=item['generation'],
                        remaining_regimes=json.loads(item['remaining_regimes']))
                   for item in db.execute(
                       'SELECT number,generation,remaining_regimes FROM scout_correction '
                       'WHERE scout_order=? ORDER BY number', (order_id,)).fetchall()]
    return {'scout_order': order_id, 'network': row['network'], 'generation': row['generation'],
            'day': row['day'], 'status': row['status'], 'frontier': json.loads(row['frontier']),
            'decision': json.loads(row['decision']), 'selected': json.loads(row['selected']),
            'policies': json.loads(row['policies']),
            'edge_trees': json.loads(row['edge_trees']), 'tickets': tickets,
            'corrections': corrections}


# --------------------------------------------------------------------------- #
# Tickets and late corrections
# --------------------------------------------------------------------------- #

def _tickets(db, order_id):
    return [dict(row, trees=json.loads(row['trees'])) for row in db.execute(
        'SELECT * FROM scout_ticket WHERE scout_order=? ORDER BY sequence', (order_id,)).fetchall()]


def _regime_state(db, network):
    regimes_list = _load_regimes(db, network)
    return {item['regime']: item for item in regimes_list}


def _current_belief(regimes, tickets, start):
    """Regimes still consistent with every plate color and edge already signed off."""
    belief = set(regimes)
    node = start
    for ticket in tickets:
        belief = {r for r in belief
                  if ticket['edge'] not in regimes[r]['closed']
                  and regimes[r]['colors'][node] == ticket['departure_color']
                  and regimes[r]['colors'][ticket['head']] == ticket['arrival_color']}
        node = ticket['head']
    return belief, node


def _policy_after_corrections(db, order_id):
    """Latest decision/policy/edge-tree version published by a correction, else the order's.

    The decision returned is always the policy chosen against the stated limits at the
    time the version was published, in the stored node|color key form.
    """
    row = db.execute('SELECT * FROM scout_correction WHERE scout_order=? ORDER BY number DESC LIMIT 1',
                     (order_id,)).fetchone()
    if row is None:
        order = _order_record(db, order_id)
        return (json.loads(order['decision']), json.loads(order['policies']),
                json.loads(order['edge_trees']), None)
    return (json.loads(row['decision']), json.loads(row['policies']),
            json.loads(row['edge_trees']), row)


def _active_policy(db, order_id):
    """The single policy chosen for the active version, with its decision and makespan."""
    decision, policies, _edge_trees, correction = _policy_after_corrections(db, order_id)
    matching = [policy for policy in policies
                if _decision_map(policy) == decision]
    if matching:
        policy = matching[0]
    else:
        policy = min(policies, key=lambda p: (p['people'], p['makespan']))
    return {'decision': decision, 'makespan': policy['makespan'], 'people': policy['people']}


def submit_ticket(db, data):
    order_id = _name(data.get('scout_order'), 'scout_order')
    order = _order_record(db, order_id)
    if order['status'] == 'arrived':
        raise ServiceError(409, 'order_complete', 'The crew already reached the work site')
    network_row = load_network(db, order['network'])
    edges = {edge['edge']: edge for edge in json.loads(network_row['edges'])}
    regimes = _regime_state(db, order['network'])
    prior = _tickets(db, order_id)
    sequence = len(prior) + 1
    edge_id = _name(data.get('edge'), 'edge')
    if edge_id not in edges:
        raise ValueError('edge is not part of the network')
    edge = edges[edge_id]
    belief, node = _current_belief(regimes, prior, network_row['start_node'])
    departure_color = data.get('departure_color')
    if sequence == 1:
        if node != network_row['start_node'] or departure_color is None:
            raise ValueError('the first ticket needs the plate color read at the start node')
        departure_color = _name(departure_color, 'departure_color')
    else:
        departure_color = prior[-1]['arrival_color']
    arrival_color = _name(data.get('arrival_color'), 'arrival_color')
    if edge['tail'] != node:
        raise ServiceError(409, 'edge_tail_mismatch', 'The next edge must leave the current node')
    if not belief:
        raise ServiceError(409, 'belief_exhausted', 'Observed signs match no declared regime')
    observed = {r for r in belief if regimes[r]['colors'][node] == departure_color}
    if not observed:
        raise ServiceError(409, 'plate_conflict', 'No remaining regime shows that color here')
    # The plate already narrowed the belief to one color group; the edge only has to
    # be open under the regimes still consistent with everything observed so far.
    blocked = sorted(r for r in observed if edge_id in regimes[r]['closed'])
    if blocked:
        raise ServiceError(409, 'edge_closed', f"Edge is closed under regime {blocked[0]}")
    decision, _policies, edge_trees, _ = _policy_after_corrections(db, order_id)
    directed = decision.get(f'{node}|{departure_color}')
    if directed != edge_id:
        raise ServiceError(409, 'policy_violation',
                           f'The scout order directs edge {directed} from this plate')
    arriving = {r for r in observed if regimes[r]['colors'][edge['head']] == arrival_color}
    if not arriving:
        raise ServiceError(409, 'plate_conflict', 'No remaining regime shows that color at the node')
    if edge['head'] in {ticket['head'] for ticket in prior} | {network_row['start_node']}:
        raise ServiceError(409, 'node_revisited', 'The route must not turn back to a visited node')
    # The promised whole-trip worst-case time belongs to the policy chosen when the
    # active version was published; later corrections never rewrite an issued ticket.
    promised = _active_policy(db, order_id)['makespan']
    trees = edge_trees.get(edge_id, [])
    db.execute('''INSERT INTO scout_ticket
        (scout_order,sequence,edge,tail,head,departure_color,arrival_color,hours,trees,promised_makespan)
        VALUES(?,?,?,?,?,?,?,?,?,?)''',
               (order_id, sequence, edge_id, edge['tail'], edge['head'], departure_color,
                arrival_color, edge['hours'], encode(trees), promised))
    status = 'arrived' if edge['head'] == network_row['goal_node'] else order['status']
    db.execute('UPDATE scout_order SET status=? WHERE scout_order=?', (status, order_id))
    return {'scout_order': order_id, 'sequence': sequence, 'edge': edge_id,
            'tail': edge['tail'], 'head': edge['head'], 'departure_color': departure_color,
            'arrival_color': arrival_color, 'hours': edge['hours'], 'trees': trees,
            'promised_makespan_hours': promised, 'remaining_regimes': sorted(arriving),
            'status': status}


def read_ticket(db, data):
    order_id = _name(data.get('scout_order'), 'scout_order')
    _order_record(db, order_id)
    sequence = intake.integer(data.get('sequence'), 'sequence', 1)
    row = db.execute('SELECT * FROM scout_ticket WHERE scout_order=? AND sequence=?',
                     (order_id, sequence)).fetchone()
    if row is None:
        raise ServiceError(404, 'ticket_missing', 'Road ticket was not found')
    return {'scout_order': order_id, 'sequence': sequence, 'edge': row['edge'],
            'tail': row['tail'], 'head': row['head'], 'departure_color': row['departure_color'],
            'arrival_color': row['arrival_color'], 'hours': row['hours'],
            'trees': json.loads(row['trees']), 'promised_makespan_hours': row['promised_makespan']}


def correct_order(db, data):
    """Apply a late drawing correction to the not-yet-walked remainder of an order.

    Already signed segments keep the trees and hours recorded on their tickets; only
    edge trees ahead of the crew are recomputed against the new generation, and the
    policy is re-synthesized over the regimes still consistent with the observations.
    """
    order_id = _name(data.get('scout_order'), 'scout_order')
    order = _order_record(db, order_id)
    network_row = load_network(db, order['network'])
    new_generation = projection.generation(db, data.get('generation'))
    if new_generation < order['generation']:
        raise ServiceError(409, 'generation_rollback', 'Corrections must reference a newer publication')
    edges = json.loads(network_row['edges'])
    regimes = _regime_state(db, order['network'])
    prior = _tickets(db, order_id)
    belief, node = _current_belief(regimes, prior, network_row['start_node'])
    if not belief:
        raise ServiceError(409, 'belief_exhausted', 'Observed signs match no declared regime')
    edge_trees = _edge_trees(db, new_generation, network_row['scope'], edges, network_row['day'])
    # A correction already recorded against this exact state is idempotent: retries
    # return the stored number rather than appending another correction row.
    fingerprint = encode((new_generation, sorted(belief)))
    existing = db.execute('''SELECT number,generation,decision,policies,edge_trees,remaining_regimes
        FROM scout_correction WHERE scout_order=? ORDER BY number DESC LIMIT 1''',
                          (order_id,)).fetchone()
    if existing is not None:
        stored_regimes = json.loads(existing['remaining_regimes'])
        stored_fp = encode((existing['generation'], stored_regimes))
        if stored_fp == fingerprint:
            policies = json.loads(existing['policies'])
            committed_trees = {tree for ticket in prior for tree in ticket['trees']}
            if not policies:
                return {'scout_order': order_id, 'number': existing['number'],
                        'generation': new_generation, 'feasible': False,
                        'remaining_regimes': stored_regimes,
                        'reason': 'no_policy_reaches_goal_under_remaining_regimes',
                        'replayed': True}
            remainder_trees = {tree for policy in policies for tree in policy['trees']}
            review = remainder_review(committed_trees, remainder_trees, prior, policies)
            return {'scout_order': order_id, 'number': existing['number'],
                    'generation': new_generation, 'feasible': True,
                    'remaining_regimes': stored_regimes,
                    'decision': json.loads(existing['decision']),
                    'committed_trees': sorted(committed_trees), **review, 'replayed': True}
    # Trees already watched under earlier tickets stay reserved even if a later sheet
    # renames or removes them on the remainder.
    committed_trees = {tree for ticket in prior for tree in ticket['trees']}
    sub_regimes = {name: regimes[name] for name in belief}
    policies = solve_policies(edges, sub_regimes, edge_trees, node, network_row['goal_node'])
    number = db.execute('SELECT COALESCE(MAX(number),0)+1 FROM scout_correction WHERE scout_order=?',
                        (order_id,)).fetchone()[0]
    if not policies:
        db.execute('''INSERT INTO scout_correction
            (scout_order,number,generation,remaining_regimes,decision,policies,edge_trees)
            VALUES(?,?,?,?,?,?,?)''',
                   (order_id, number, new_generation, encode(sorted(belief)), encode([]),
                    encode([]), encode(edge_trees)))
        return {'scout_order': order_id, 'number': number, 'generation': new_generation,
                'feasible': False, 'remaining_regimes': sorted(belief),
                'reason': 'no_policy_reaches_goal_under_remaining_regimes', 'replayed': False}
    chosen = min(policies, key=lambda p: (p['people'], p['makespan']))
    decision = _serialize_policy(chosen)['decision']
    serialized = [_serialize_policy(policy) for policy in policies]
    db.execute('''INSERT INTO scout_correction
        (scout_order,number,generation,remaining_regimes,decision,policies,edge_trees)
        VALUES(?,?,?,?,?,?,?)''',
               (order_id, number, new_generation, encode(sorted(belief)), encode(decision),
                encode(serialized), encode(edge_trees)))
    # Re-plan people: committed protectors plus distinct trees on every possible remainder.
    remainder_trees = {tree for policy in policies for tree in policy['trees']}
    review = remainder_review(committed_trees, remainder_trees, prior, policies)
    return {'scout_order': order_id, 'number': number, 'generation': new_generation,
            'feasible': True, 'remaining_regimes': sorted(belief), 'decision': decision,
            'committed_trees': sorted(committed_trees), **review, 'replayed': False}


def remainder_review(committed_trees, remainder_trees, prior, policies):
    people = len(committed_trees | remainder_trees)
    elapsed = sum(ticket['hours'] for ticket in prior)
    slowest = elapsed + max(policy['makespan'] for policy in policies)
    return {'people_required': people, 'slowest_trip_hours': slowest,
            'elapsed_hours': elapsed, 'committed_people': len(committed_trees)}
