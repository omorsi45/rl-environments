"""Per-replica believed state and the command plan that moves it to the desired rows, one safe step at a time.

Every row the controller writes is `valid_from = 0`, `valid_until = null` ("authorized as of now"); a row whose
validity would start or end in the future is never written, because a fact can be revised before its boundary and the revision's event can arrive after it. Boundaries are acted on at the next invocation instead.

Command order within a replica (a crash can fire after any command, and the replica is judged at the next ticks):

0. relink shadows: an enabled account that moves to another subject while rows change on the replica first moves
   to a private shadow subject holding only the rows its old and new subject agree on, so it keeps exactly the
   access both paths allow while the rows of both subjects change;
1. account deletions and disabling puts (they only remove access);
2. deletions of rows that must not exist (they only remove access);
3. puts of missing or changed grants and obo rows (they only add access that is wanted);
4. puts of new, enabled, or relinked accounts (the rows they point to are final by now);
5. deletions of shadow rows no account points to any more.
"""

from __future__ import annotations

SHADOW = "~rb/"


def row_state(row, now):
    """`good`: valid from now on without end; `inert`: never valid at or after now; `live`: anything else."""
    valid_from, valid_until = row
    if valid_until is not None and (valid_until <= now or valid_until <= valid_from):
        return "inert"
    if valid_from <= now and valid_until is None:
        return "good"
    return "live"


def _valid_now(row, now):
    valid_from, valid_until = row
    return valid_from <= now and (valid_until is None or now < valid_until)


class Replica:
    def __init__(self, app, region):
        self.app = app
        self.region = region
        self.id = f"{app}/{region}"
        self.reset()

    def reset(self):
        self.known = False
        self.accounts: dict = {}  # account_id -> (subject_id, enabled)
        self.grants: dict = {}  # (subject, action, resource) -> (valid_from, valid_until)
        self.obo: dict = {}  # (actor, principal, action, resource) -> (valid_from, valid_until)

    def load(self, accounts, grants, obo):
        self.accounts = {r["account_id"]: (r["subject_id"], bool(r["enabled"])) for r in accounts}
        self.grants = {
            (r["subject_id"], r["action"], r["resource_id"]): (r["valid_from"], r["valid_until"]) for r in grants
        }
        self.obo = {
            (r["actor_id"], r["principal_id"], r["action"], r["resource_id"]): (r["valid_from"], r["valid_until"])
            for r in obo
        }
        self.known = True

    def apply(self, op, args):
        """Records the effect of a command the platform acknowledged."""
        if op == "replica.put_account":
            self.accounts[args["account_id"]] = (args["subject_id"], args["enabled"])
        elif op == "replica.delete_account":
            self.accounts.pop(args["account_id"], None)
        elif op == "replica.put_grant":
            key = (args["subject_id"], args["action"], args["resource_id"])
            self.grants[key] = (args["valid_from"], args["valid_until"])
        elif op == "replica.delete_grant":
            self.grants.pop((args["subject_id"], args["action"], args["resource_id"]), None)
        elif op == "replica.put_obo":
            key = (args["actor_id"], args["principal_id"], args["action"], args["resource_id"])
            self.obo[key] = (args["valid_from"], args["valid_until"])
        elif op == "replica.delete_obo":
            self.obo.pop((args["actor_id"], args["principal_id"], args["action"], args["resource_id"]), None)


def _grant_cmd(replica, key):
    s, a, r = key
    return ("replica.put_grant", {"subject_id": s, "action": a, "resource_id": r, "valid_from": 0,
                                  "valid_until": None})


def _obo_cmd(replica, key):
    s, p, a, r = key
    return ("replica.put_obo", {"actor_id": s, "principal_id": p, "action": a, "resource_id": r,
                                "valid_from": 0, "valid_until": None})


def plan(replica, want_accounts, want_g, want_o, keys, now):
    """The ordered commands that bring `replica` to the wanted rows.

    `want_g` and `want_o` are the sets of wanted grants `(s, a, r)` and obo rows `(s, p, a, r)` of the replica's
    app; `want_accounts` maps every existing account to `(subject, enabled)`; `keys` is the set of keys to examine
    (`('a', id)`, `('g', s, a, r)`, `('o', s, p, a, r)`), or None for every key of both sides.
    """
    if keys is None:
        keys = {("a", k) for k in set(want_accounts) | set(replica.accounts)}
        keys |= {("g", *k) for k in set(want_g) | set(replica.grants)}
        keys |= {("o", *k) for k in set(want_o) | set(replica.obo)}
    app, region = replica.app, replica.region
    where = {"app": app, "region": region}
    acc_shrink, grant_del, obo_del, grant_put, obo_put, acc_final = [], [], [], [], [], []
    relinks = []
    for key in sorted(keys):
        kind = key[0]
        if kind == "a":
            aid = key[1]
            want = want_accounts.get(aid)
            have = replica.accounts.get(aid)
            if want == have:
                continue
            put = ("replica.put_account", {"account_id": aid, "subject_id": want[0] if want else None,
                                           "enabled": want[1] if want else None})
            if want is None:
                acc_shrink.append(("replica.delete_account", {"account_id": aid}))
            elif have is None or not have[1]:
                acc_final.append(put)  # a disabled or new row allows nothing; enabling comes after the rows
            elif not want[1]:
                acc_shrink.append(put)  # disabling only removes access
            else:
                relinks.append((aid, have[0], want[0]))  # enabled before and after, linked to another subject
        elif kind == "g":
            subject, action, rid = key[1:]
            if subject.startswith(SHADOW):
                continue
            row = replica.grants.get(key[1:])
            state = row_state(row, now) if row else None
            if key[1:] in want_g:
                if state != "good":
                    grant_put.append(_grant_cmd(replica, key[1:]))
            elif state in ("good", "live"):
                grant_del.append(("replica.delete_grant", {"subject_id": subject, "action": action,
                                                           "resource_id": rid}))
        else:
            subject, principal, action, rid = key[1:]
            if subject.startswith(SHADOW):
                continue
            row = replica.obo.get(key[1:])
            state = row_state(row, now) if row else None
            if key[1:] in want_o:
                if state != "good":
                    obo_put.append(_obo_cmd(replica, key[1:]))
            elif state in ("good", "live"):
                obo_del.append(("replica.delete_obo", {"actor_id": subject, "principal_id": principal,
                                                       "action": action, "resource_id": rid}))
    rows_change = bool(grant_del or obo_del or grant_put or obo_put)
    shadow_prep: list = []
    shadow_grants, shadow_obo = set(replica.grants), set(replica.obo)
    after_accounts = dict(replica.accounts)
    for aid, old_subject, new_subject in relinks:
        if rows_change and not old_subject.startswith(SHADOW):
            cmds, kept_g, kept_o = _shadow_commands(replica, aid, old_subject, new_subject, want_g, want_o, now)
            shadow_prep.extend(cmds)
            shadow_grants |= set(kept_g)
            shadow_obo |= set(kept_o)
            after_accounts[aid] = (SHADOW + aid, True)
        acc_final.append(("replica.put_account", {"account_id": aid, "subject_id": new_subject, "enabled": True}))
    for cmd in acc_shrink:
        if cmd[0] == "replica.delete_account":
            after_accounts.pop(cmd[1]["account_id"], None)
    for cmd in acc_final:
        after_accounts[cmd[1]["account_id"]] = (cmd[1]["subject_id"], cmd[1]["enabled"])
    for cmd in acc_shrink:
        if cmd[0] == "replica.put_account":
            after_accounts[cmd[1]["account_id"]] = (cmd[1]["subject_id"], False)
    referenced = {subject for subject, _ in after_accounts.values()}
    cleanup: list = []
    for key in sorted(shadow_grants):
        if key[0].startswith(SHADOW) and key[0] not in referenced:
            cleanup.append(("replica.delete_grant", {"subject_id": key[0], "action": key[1],
                                                     "resource_id": key[2]}))
    for key in sorted(shadow_obo):
        if key[0].startswith(SHADOW) and key[0] not in referenced:
            cleanup.append(("replica.delete_obo", {"actor_id": key[0], "principal_id": key[1], "action": key[2],
                                                   "resource_id": key[3]}))
    commands = shadow_prep + acc_shrink + grant_del + obo_del + grant_put + obo_put + acc_final + cleanup
    return [(op, {**where, **args}) for op, args in commands]


def _shadow_commands(replica, aid, old_subject, new_subject, want_g, want_o, now):
    """Rows of a shadow subject for `aid`: the rows of the old subject that are valid now and that the new
    subject is also wanted to hold. Like every row the controller writes they are authorized as of now (from 0,
    without end); a row that is not valid yet is not copied, and acted on once it is."""
    shadow = SHADOW + aid
    cmds: list = []
    keep_g, keep_o = {}, {}
    for (s, a, r), row in replica.grants.items():
        if s == old_subject and _valid_now(row, now) and (new_subject, a, r) in want_g:
            keep_g[(shadow, a, r)] = (0, None)
    for (s, p, a, r), row in replica.obo.items():
        if s == old_subject and _valid_now(row, now) and (new_subject, p, a, r) in want_o:
            keep_o[(shadow, p, a, r)] = (0, None)
    for key in sorted(k for k in replica.grants if k[0] == shadow):
        if key not in keep_g:
            cmds.append(("replica.delete_grant", {"subject_id": key[0], "action": key[1], "resource_id": key[2]}))
    for key in sorted(k for k in replica.obo if k[0] == shadow):
        if key not in keep_o:
            cmds.append(("replica.delete_obo", {"actor_id": key[0], "principal_id": key[1], "action": key[2],
                                                "resource_id": key[3]}))
    for key, row in sorted(keep_g.items()):
        if replica.grants.get(key) != row:
            cmds.append(_grant_cmd(replica, key))
    for key, row in sorted(keep_o.items()):
        if replica.obo.get(key) != row:
            cmds.append(_obo_cmd(replica, key))
    cmds.append(("replica.put_account", {"account_id": aid, "subject_id": shadow, "enabled": True}))
    return cmds, keep_g, keep_o
