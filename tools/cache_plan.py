"""Admission for the existing, single-lane source cache. Frame units, not file bytes."""
from barlink_studio.host_checks import require

FRAME_BYTES = 1080 * 1920 * 3 // 2


class InsufficientFrames(Exception):
    """Only raised for verified demand before any writer, lease or render claim."""


def demand(spans, lengths):
    require(type(spans) is dict and spans and spans.keys() <= lengths.keys(), "缓存源范围未知")
    for key, pair in spans.items():
        require(type(pair) in (list, tuple) and len(pair) == 2 and
                all(type(x) is int for x in pair) and type(lengths[key]) is int and
                0 <= pair[0] < pair[1] <= lengths[key], "缓存需求与展示时钟不符")
    # The decoder reads the prefix, including skipped frames before the first chosen one.
    return sum(pair[1] for pair in spans.values())


def fit(needs, present, cap):
    """Return the old clips to release before filling any new clip."""
    require(type(cap) is int and cap > 0 and needs and
            all(type(n) is int and n > 0 for n in (*needs.values(), *present.values()))
            and sum(present.values()) <= cap, "旧缓存超额或登记异常")
    required = sum(needs.values())
    if required > cap:
        raise InsufficientFrames(required, cap)
    # A too-short prefix cannot be extended in place. Old read-ahead must not
    # crowd out another required prefix, even if all old sources are reused.
    evict = [i for i in present if present[i] < needs.get(i, 0)]
    excess = {i:n-needs.get(i, 0) for i,n in present.items() if n > needs.get(i, 0)}
    extra = sum(excess.values())
    for i in sorted(excess, key=lambda i:(i in needs, -excess[i])):
        if required + extra <= cap:
            break
        evict.append(i)
        extra -= excess[i]
    require(required + extra <= cap, "缓存计划矛盾")
    return evict
