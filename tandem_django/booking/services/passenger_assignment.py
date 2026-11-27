"""Bipartite matching between pilots and passengers, respecting pilot weight ranges."""


def max_pilot_matching(pilots, passenger_weights):
    """Return the maximum number of passengers that can be flown by distinct pilots.

    ``pilots`` is a list of objects with ``in_weight_range(weight)``.
    """
    match_of_pilot = {}

    def try_assign(passenger_index, seen):
        for pilot_index, pilot in enumerate(pilots):
            if pilot_index in seen or not pilot.in_weight_range(passenger_weights[passenger_index]):
                continue
            seen.add(pilot_index)
            current = match_of_pilot.get(pilot_index)
            if current is None or try_assign(current, seen):
                match_of_pilot[pilot_index] = passenger_index
                return True
        return False

    return sum(1 for i in range(len(passenger_weights)) if try_assign(i, set()))
