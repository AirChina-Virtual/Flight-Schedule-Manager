"""FR24 timetable clocks used by both plan calibration and exclusive slot matching (UTC seconds)."""
from .util_time import round_ts


def published_arrival(sched_dep, sched_arr):
    """Keep the time of day, not FR24's sometimes incorrect arrival date."""
    if not sched_dep or sched_dep <= 0 or not sched_arr or sched_arr <= 0 or sched_dep % 300 or sched_arr % 300:
        return None
    block = (sched_arr - sched_dep) % 86400
    if not 0 < block <= 20 * 3600:
        return None
    return sched_arr if sched_arr - sched_dep == block else sched_dep + block


def projected_arrival(sched_dep, real_dep, real_arr, round_min):
    """Remove the departure delay without treating the result as a published arrival."""
    if not sched_dep or not real_dep or not real_arr or real_arr < real_dep:
        return None
    return round_ts(sched_dep + (real_arr - real_dep), round_min)


def bank_times(sched_dep, real_dep, arrival, round_min):
    """Return an importable clock pair. Assignment itself keeps the exact departure."""
    if sched_dep:
        dep = sched_dep if sched_dep % 300 == 0 else round_ts(sched_dep, round_min)
    else:
        dep, arrival = round_ts(real_dep, round_min), round_ts(arrival, round_min)
    # Valid :05/:15/etc. are left alone, even with ten-minute rounding of estimates.
    # A finer real-time setting is useful for evidence but not a timetable grid.
    return round_ts(dep, 5), round_ts(arrival, 5)
