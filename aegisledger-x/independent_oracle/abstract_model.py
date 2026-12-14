"""Independent abstract model of the archival storage service in docs/CONTRACT.md.

Standard library only. Everything here is derived from the English contract; the section
numbers in comments refer to that document.
"""

import re
from dataclasses import dataclass

MODULUS = 2305843009213693951  # 2^61 - 1 (section 1)

_NUM = re.compile(r"(0|[1-9][0-9]*)")  # canonical natural number, ASCII digits only (preamble)


def _nat(token):
    """Parse a canonical natural number, or return None."""
    if _NUM.fullmatch(token) is None:
        return None
    return int(token)


def digest(txn_id, writes):
    """Digest formula of section 1; writes are taken in the order given."""
    acc = txn_id % MODULUS
    for k, v in writes:
        acc = (acc * 1000003 + k * 8191 + v + 1) % MODULUS
    return acc


def _pairs(text, sep):
    """Parse '<k>S<v>,...' (or '-' for the empty list) into a tuple of pairs, or None."""
    if text == "-":
        return ()
    out = []
    for item in text.split(","):
        parts = item.split(sep)
        if len(parts) != 2:
            return None
        k, v = _nat(parts[0]), _nat(parts[1])
        if k is None or v is None:
            return None
        out.append((k, v))
    return tuple(out)


def parse_op(line):
    """Parse one operation line (section 2); None if it is a parse error."""
    if not isinstance(line, str):
        return None
    tokens = line.split(" ")
    word = tokens[0]
    n = len(tokens)
    if word in ("snapshot", "checkpoint", "audit"):
        return (word,) if n == 1 else None
    if word == "read":
        if n != 2:
            return None
        k = _nat(tokens[1])
        return None if k is None else ("read", k)
    if word == "readat":
        if n != 3:
            return None
        s, k = _nat(tokens[1]), _nat(tokens[2])
        return None if s is None or k is None else ("readat", s, k)
    if word == "compact":
        if n != 2:
            return None
        c = _nat(tokens[1])
        return None if c is None else ("compact", c)
    if word == "commit":
        if n != 3:
            return None
        i = _nat(tokens[1])
        writes = _pairs(tokens[2], "=")
        if i is None or writes is None:
            return None
        return ("commit", i, writes)
    return None


def _valid(writes):
    """A transaction is valid iff its writes are non-empty with distinct keys (section 1)."""
    keys = [k for k, _ in writes]
    return len(writes) > 0 and len(set(keys)) == len(keys)


def _state(txns, s):
    """The map after applying the first s transactions (section 1)."""
    m = {}
    for _, writes in txns[:s]:
        for k, v in writes:
            m[k] = v
    return m


def _decode_slot(line):
    """Decode a slot line (section 6). None means bad (including any undecodable line)."""
    t = line.split(" ")
    if t[0] != "ok" or len(t) < 3:
        return None
    kind = t[1]
    if kind == "txn":
        if len(t) != 5:
            return None
        seq, i, ps = _nat(t[2]), _nat(t[3]), _pairs(t[4], ":")
        if seq is None or i is None or ps is None:
            return None
        return ("txn", seq, i, ps)
    if kind == "image":
        if len(t) != 4:
            return None
        seq, ps = _nat(t[2]), _pairs(t[3], ":")
        if seq is None or ps is None:
            return None
        return ("image", seq, ps)
    if kind == "receipt":
        if len(t) != 5:
            return None
        nums = [_nat(x) for x in t[2:5]]
        if any(x is None for x in nums):
            return None
        return ("receipt", *nums)
    if kind in ("pin", "horizon"):
        if len(t) != 3:
            return None
        x = _nat(t[2])
        return None if x is None else (kind, x)
    return None


@dataclass(frozen=True)
class Archive:
    """Abstract state (log, horizon, pins); a hashable value (sections 1 to 4)."""

    txns: tuple  # ((id, ((k, v), ...)), ...) in commit order
    horizon: int
    pins: frozenset

    @staticmethod
    def empty():
        return Archive((), 0, frozenset())

    def _receipt(self, position):
        i, writes = self.txns[position]
        return {"seq": position + 1, "txn": i, "digest": digest(i, writes)}

    def _available(self, s):
        return s in self.pins or (self.horizon <= s <= len(self.txns))

    def apply(self, op):
        """Step by one operation; returns (response as a JSON-shaped dict, new archive)."""
        kind = op[0]
        length = len(self.txns)
        if kind == "commit":
            _, i, writes = op
            if not _valid(writes):
                return {"rejected": True}, self
            for pos, (tid, _) in enumerate(self.txns):
                if tid == i:
                    return {"duplicate": self._receipt(pos)}, self
            new = Archive(self.txns + ((i, tuple(writes)),), self.horizon, self.pins)
            return {"committed": new._receipt(length)}, new
        if kind == "read":
            return {"value": _state(self.txns, length).get(op[1])}, self
        if kind == "readat":
            _, s, k = op
            if not self._available(s):
                return {"unavailable": True}, self
            return {"value": _state(self.txns, s).get(k)}, self
        if kind == "snapshot":
            return {"snapshotted": length}, Archive(self.txns, self.horizon, self.pins | {length})
        if kind == "checkpoint":
            return {"ok": True}, self
        if kind == "compact":
            c = op[1]
            if self.horizon <= c <= length:
                return {"ok": True}, Archive(self.txns, c, self.pins)
            return {"rejected": True}, self
        if kind == "audit":
            return {"receipts": [self._receipt(p) for p in range(length)]}, self
        raise ValueError(f"unknown operation {op!r}")

    def admits(self, slot_line):
        """Durable-state rule (section 8) for one slot line; undecodable lines are bad slots."""
        e = _decode_slot(slot_line)
        if e is None:
            return True
        length = len(self.txns)
        kind = e[0]
        if kind == "txn":
            _, seq, i, ps = e
            return self.horizon < seq <= length and self.txns[seq - 1] == (i, ps)
        if kind == "image":
            _, seq, ps = e
            if not (seq in self.pins or self.horizon <= seq):
                return False
            if seq > length:
                return False
            keys = [k for k, _ in ps]
            if len(set(keys)) != len(keys):
                return False
            return dict(ps) == _state(self.txns, seq)
        if kind == "receipt":
            _, seq, i, d = e
            return 1 <= seq <= length and self._receipt(seq - 1) == {"seq": seq, "txn": i, "digest": d}
        if kind == "pin":
            return e[1] in self.pins
        if kind == "horizon":
            return e[1] == self.horizon
        return False
