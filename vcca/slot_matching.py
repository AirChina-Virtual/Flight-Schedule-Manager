"""Exclusive assignment on connected, at-most-12-hour UTC candidate graphs (no external solver)."""
from bisect import bisect_left, bisect_right
from collections import defaultdict

RADIUS = 12 * 3600


def within(dep, arr, flight, tolerance, *, library=False):
    """A projected arrival can distinguish slots, but cannot refute a library clock."""
    if abs(dep-flight.clock_dep)>tolerance[0]*60:
        return False
    if library and flight.projected_arr is not None:
        return True
    if flight.clock_arr is None:
        return flight.admitted==(dep,arr)
    return abs(arr-flight.clock_arr)<=tolerance[1]*60


def _minimum(matrix):
    """Rectangular Hungarian algorithm; dummy columns represent an unclaimed occurrence."""
    n = len(matrix)
    if not n:
        return 0, [], [], []
    m = len(matrix[0])
    u, v, owner, prev = [0]*(n+1), [0]*(m+1), [0]*(m+1), [0]*(m+1)
    for i in range(1, n+1):
        owner[0] = i
        j = 0
        best, used = [float("inf")]*(m+1), {0}
        while True:
            row = owner[j]
            delta, nxt = float("inf"), 0
            for k, val in enumerate(matrix[row-1], 1):
                if k in used:
                    continue
                cost = val - u[row] - v[k]
                if cost < best[k]:
                    best[k], prev[k] = cost, j
                if best[k] < delta:
                    delta, nxt = best[k], k
            for k in range(m+1):
                if k in used:
                    u[owner[k]] += delta
                    v[k] -= delta
                else:
                    best[k] -= delta
            j = nxt
            used.add(j)
            if not owner[j]:
                break
        while j:
            owner[j] = owner[prev[j]]
            j = prev[j]
    choice = [-1]*n
    for j in range(1, m+1):
        if owner[j]:
            choice[owner[j]-1] = j-1
    return -v[0], choice, u[1:], v[1:]


def match(occurrences, flights, available, tolerance, *, in_tolerance_only=False):
    """Return unique claims, ambiguous occurrence indices and all reserved flight indices."""
    ordered = sorted(available, key=lambda f: flights[f].clock_dep)
    times = [flights[f].clock_dep for f in ordered]
    edges, users = {}, defaultdict(list)
    for i, occ in enumerate(occurrences):
        anchors = occ.anchors()
        candidates = {f for dep,_ in anchors for f in ordered[bisect_left(times,dep-RADIUS):bisect_right(times,dep+RADIUS)]}
        if in_tolerance_only or occ.positive_only:
            candidates = {f for f in candidates if any(within(d,a,flights[f],tolerance,
                          library=occ.library and (d,a)==(occ.own,occ.own_arr)) for d,a in anchors)}
        if candidates:
            edges[i] = candidates
            for f in candidates:
                users[f].append(i)
    claims, ambiguous, reserved = {}, set(), set()
    remaining = set(edges)
    while remaining:
        rows, cols, todo = [], set(), [remaining.pop()]
        while todo:
            i = todo.pop()
            rows.append(i)
            for f in edges[i]:
                if f not in cols:
                    cols.add(f)
                    for other in users[f]:
                        if other in remaining:
                            remaining.remove(other)
                            todo.append(other)
        if len(rows) == len(cols) == 1:
            f, = cols
            claims[rows[0]] = f
            reserved.add(f)
            continue
        cols = sorted(cols)
        n, m = len(rows), len(cols)
        k = min(n, m)
        # Original library clocks go first. Among those original departures the
        # full pair can distinguish rivals; a paired plan cannot steal their flight.
        unit = k * RADIUS + 1
        bonus = (k+1)*unit
        pair_bonus = (k+1)*bonus
        matrix = []
        for i in rows:
            occ = occurrences[i]
            anchors = occ.anchors()
            matrix.append([(min(abs(flights[f].clock_dep-d) for d,_ in anchors) - unit
                            - bonus * any(within(d,a,flights[f],tolerance) for d,a in anchors)
                            - pair_bonus * (occ.library and within(occ.own,occ.own_arr,flights[f],tolerance,library=True))
                            - (k+1)*pair_bonus * (occ.library and within(occ.own,occ.own_arr,flights[f],tolerance)))
                           if f in edges[i] else bonus for f in cols] + [0]*n)
        optimum, choice, u, v = _minimum(matrix)
        for r, j in enumerate(choice):
            i = rows[r]
            def signature(c):
                if c >= m:
                    return None
                a = flights[cols[c]]
                return a.clock_dep, a.clock_arr, a.dep, a.seen, a.projected_arr is not None
            if j < m:
                claims[i] = cols[j]
                reserved.add(cols[j])
            # Only tight edges can be used by another optimum. Identical evidence, even with
            # a different FR24 id, is not an ambiguity; still reserve disputed surplus flights.
            for c in range(m+1):
                if c == j or (c == m and j >= m):
                    continue
                if c == m:
                    c = min(range(m, m+n), key=lambda x: matrix[r][x]-u[r]-v[x])
                cost = matrix[r][c]
                if cost > 0 or cost != u[r]+v[c]:
                    continue
                sub = [line[:c]+line[c+1:] for idx, line in enumerate(matrix) if idx != r]
                if cost + _minimum(sub)[0] == optimum:
                    if c < m:
                        reserved.add(cols[c])
                    if signature(c) != signature(j):
                        ambiguous.add(i)
    return {i:f for i,f in claims.items() if i not in ambiguous}, ambiguous, reserved
