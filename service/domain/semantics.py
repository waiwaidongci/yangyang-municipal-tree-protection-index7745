"""Reconcile dated tree-protection buffers and check work alignments geometrically."""
from collections import defaultdict
from fractions import Fraction

INVARIANT = 'tree_work_buffers_cover_every_declared_inspection_day'


def scope(data):
    return data['scope']


def xy(value):
    from .intake import integer
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError('point must contain easting and northing in centimetres')
    return [integer(component, 'coordinate', -1000000, 1000000) for component in value]


def clean(row):
    from .intake import calendar, identifier, integer, text
    role = row.get('kind')
    if role not in ('register', 'restriction'):
        raise ValueError('kind must be register or restriction')
    start = calendar(row.get('from'), 'from')
    end = calendar(row.get('until'), 'until')
    want = integer(row.get('radius_cm'), 'radius_cm', 50, 2500)
    span = (end - start).days
    if span > 3660:
        raise ValueError('a tree register window may cover at most ten years')
    if start >= end:
        raise ValueError('buffer date interval is empty or reversed')
    return {'scope': identifier(row.get('scope'), 'drainage project'), 'tree': identifier(row.get('tree'), 'tree'),
            'kind': role, 'center': xy(row.get('center')), 'radius_cm': want, 'from': start.isoformat(),
            'until': end.isoformat(), 'plan': text(row.get('plan'), 'plan reference')}


def alignment_points(route):
    if not isinstance(route, list) or not 2 <= len(route) <= 24:
        raise ValueError('alignment requires 2–24 surveyed points')
    vertices = [xy(point) for point in route]
    if any(first == second for first, second in zip(vertices, vertices[1:])):
        raise ValueError('consecutive survey points must differ')
    return vertices


def query(data):
    from .intake import calendar, identifier
    vertices = alignment_points(data.get('alignment'))
    return {'scope': identifier(data.get('scope'), 'drainage project'), 'day': calendar(data.get('day'), 'day').isoformat(),
            'points': vertices}


def distance_sq(center, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    cx, cy = center[0] - a[0], center[1] - a[1]
    norm = dx * dx + dy * dy
    position = min(Fraction(1), max(Fraction(0), Fraction(cx * dx + cy * dy, norm)))
    return (cx - position * dx) ** 2 + (cy - position * dy) ** 2


def window_groups(rows):
    groups = defaultdict(list)
    for row in rows:
        groups[row['tree']].append(row)
    return groups


def radius_covers(anchor, proposed):
    dx = anchor['center'][0] - proposed['center'][0]
    dy = anchor['center'][1] - proposed['center'][1]
    extra = proposed['radius_cm'] - anchor['radius_cm']
    return extra >= 0 and dx * dx + dy * dy <= extra * extra


def window_cause(required, available):
    if len({(tuple(row['center']), row['radius_cm']) for row in required}) > 1:
        return 'register_perimeters_conflict'
    if not available:
        return 'published_restriction_missing'
    if not any(radius_covers(required[0], row) for row in available):
        return 'published_circle_omits_registered_perimeter'
    return None


def search(rows, q):
    selected = [row for row in rows if row['from'] <= q['day'] < row['until']]
    aligned = list(zip(q['points'], q['points'][1:]))
    matches = []
    report = []
    grazed = set()
    for tree, options in sorted(window_groups(selected).items()):
        requirements = [row for row in options if row['kind'] == 'register']
        actual = [row for row in options if row['kind'] == 'restriction']
        if requirements and (cause := window_cause(requirements, actual)):
            report.append({'tree': tree, 'cause': cause})
        for row in actual:
            crossing = [position for position, (a, b) in enumerate(aligned, 1)
                        if distance_sq(row['center'], a, b) <= row['radius_cm'] ** 2]
            if crossing:
                # One tree may appear on several sheets (original plus copies); the same
                # tree number grazing several alignment segments is still a single tree.
                grazed.add(tree)
                matches.append(dict(row, affected_segments=crossing))
    trees = sorted(grazed)
    state = 'restriction_coverage_incomplete' if report else ('work_buffer_intersected' if trees else 'work_alignment_outside_active_buffers')
    return {'outcome': state, 'matches': matches, 'trees': trees, 'tree_count': len(trees),
            'day': q['day'], 'incomplete_trees': report}


def trees_along(restrictions, points, day):
    """Distinct active tree numbers whose protection circle touches any segment.

    Tangent contact counts as an entry, and coordinates/radii compared against the
    alignment are scale invariant: enlarging circles and the polyline by the same
    factor leaves the touched tree set unchanged.
    """
    aligned = list(zip(points, points[1:]))
    grazed = set()
    for row in restrictions:
        if row['kind'] != 'restriction' or not row['from'] <= day < row['until']:
            continue
        if any(distance_sq(row['center'], a, b) <= row['radius_cm'] ** 2 for a, b in aligned):
            grazed.add(row['tree'])
    return grazed


def diagnose(rows):
    findings = []
    checked = 0
    for tree, entries in sorted(window_groups(rows).items()):
        dates = sorted({row[key] for row in entries for key in ('from', 'until')})
        for start, stop in zip(dates, dates[1:]):
            active = [row for row in entries if row['from'] <= start < row['until']]
            required = [row for row in active if row['kind'] == 'register']
            if not required:
                continue
            checked += 1
            published = [row for row in active if row['kind'] == 'restriction']
            if cause := window_cause(required, published):
                findings.append({'location': f'{tree}/{start}', 'tree': tree, 'from': start, 'until': stop,
                                 'registered': [row['id'] for row in required], 'published': [row['id'] for row in published],
                                 'minimum_radius_cm': min(row['radius_cm'] for row in required), 'suspected_cause': cause})
    return checked, findings


def corridor_evidence(db, data):
    from .projection import generation, view
    q = query(data)
    version = generation(db, data.get('generation'))
    answer = search(view(db, version, q['scope']), q)
    return {'generation': version, 'day': q['day'], 'restrictions_by_segment': [
        [row['id'] for row in answer['matches'] if index in row['affected_segments']] for index in range(1, len(q['points']))],
        'unresolved': answer['incomplete_trees']}


def offset_clearance(db, data):
    from .projection import generation, view
    from .intake import integer
    q = query(data)
    version = generation(db, data.get('generation'))
    width = integer(data.get('working_half_width_cm', 0), 'working_half_width_cm', 0, 2000)
    rows = view(db, version, q['scope'])
    points = q['points']
    evidence = []
    for record in rows:
        if record['kind'] != 'restriction' or not record['from'] <= q['day'] < record['until']:
            continue
        separation, segment = min((distance_sq(record['center'], a, b), position)
                                  for position, (a, b) in enumerate(zip(points, points[1:]), 1))
        combined_radius = record['radius_cm'] + width
        if separation <= combined_radius ** 2:
            evidence.append({'tree': record['tree'], 'id': record['id'], 'closest_segment': segment,
                             'distance_squared_cm': str(separation), 'effective_radius_cm': combined_radius})
    return {'generation': version, 'work_width_cm': width * 2, 'nearby_restrictions': evidence}
