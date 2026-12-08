"""History checker: tracks every abstract state consistent with the observations (section 7.1).

A crash leaves it unknown whether the interrupted operation took effect, so the checker keeps a
set of candidate abstract states. Standard library only.
"""

from .abstract_model import Archive, parse_op

CAP = 4096


class Violation(Exception):
    """The observations are inconsistent with every resolution, or the candidate cap was exceeded."""


class CapExceeded(Violation):
    """The candidate cap was hit: a verifier resource limit, not an engine defect."""


def _same(a, b):
    """Strict JSON equality: True is not 1, and 1 is not 1.0."""
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_same(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_same(x, y) for x, y in zip(a, b))
    return a == b


def _parse(line):
    op = parse_op(line)
    if op is None:
        raise ValueError(f"not an operation: {line!r}")
    return op


class Checker:
    def __init__(self):
        self.candidates = frozenset({Archive.empty()})

    def op(self, line, observed):
        """An `op` event answered with `observed` (a parsed JSON object)."""
        op = _parse(line)
        kept = set()
        for cand in self.candidates:
            response, nxt = cand.apply(op)
            if _same(response, observed):
                kept.add(nxt)
        if not kept:
            raise Violation(f"no candidate state predicts {observed!r} for {line!r}")
        self.candidates = frozenset(kept)

    def crash(self, line):
        """A `crash` event: the operation may or may not have taken effect, per candidate."""
        op = _parse(line)
        out = set(self.candidates)
        for cand in self.candidates:
            out.add(cand.apply(op)[1])
        if len(out) > CAP:
            raise CapExceeded(f"more than {CAP} candidate states")
        self.candidates = frozenset(out)

    def restart(self):
        """A `restart` event changes nothing abstractly."""

    def faithful(self, files):
        # Callers check this only at quiescent points (right after an answered op, or after the
        # restart that closes a clean process, which changes neither disk nor candidates).
        """True if some candidate admits every slot line in every file (section 8)."""
        lines = [line for f in files for line in f]
        return any(all(c.admits(line) for line in lines) for c in self.candidates)
