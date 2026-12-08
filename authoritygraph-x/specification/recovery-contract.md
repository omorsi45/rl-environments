# Recovery contract: crashes, restarts, and the checkpoint store

A controller is judged from the state it inherits: replicas and a checkpoint store written by an earlier controller version, which may be wrong. It must recover from that state and keep working through crashes and replica outages. The time bounds it must meet are in the consistency contract: recovery windows [TEMP-2], outage extension [TEMP-3], and liveness [TEMP-6].

**[PROTO-7]** Crashes and restarts:

- A scenario schedules crashes as `(tick t, point)`. A scheduled crash fires in the first invocation that runs at or after tick `t`, and that invocation consumes it however the invocation ends. Each invocation consumes at most one scheduled crash, the earliest due first. Any two scheduled failure events (a crash tick, an outage start, an outage end) are at least 15 ticks apart. A crash may be scheduled at a scenario's `start_tick`; it fires in the run's first invocation.
- Point `after_command:<k>` (k >= 1): the platform kills the controller right after it has processed the k-th `command` message of that invocation, counting every command message whatever its kind (`log` and checkpoint commands included) and whatever its outcome. That command's effect, if any, is applied; its reply is not sent.
- Point `before_replica:<app>/<region>`: the platform kills the controller right before it processes the first replica command naming that replica, whether or not the command would succeed. That command has no effect. A **replica command** naming a replica is any `command` message whose `c` is an object whose `op` is one of the seven `replica.` commands of [PROTO-5] and whose `args` is an object with `app` and `region` equal to that replica's app and region.
- If the invocation's `done` arrives before the point is reached, the platform kills the controller on `done`, before acknowledgement: the invocation ends with status `crash`, reason `scheduled`, and its deliveries are redelivered [EVT-3].
- Every command applied before a kill stays applied; there is no rollback of replicas or of the checkpoint store.
- After a crash of any reason in the invocation at tick `t_c`, the controller is down at ticks `t_c + 1` to `t_c + RESTART_DELAY - 1` and is started again at the controller phase of tick `t_c + RESTART_DELAY` (`RESTART_DELAY = 3`). While it is down, deliveries and `replica_available` triggers queue [EVT-4]; `tick` triggers do not [TIME-2]. The first invocation after a restart carries `start`, the queued `replica_available` triggers, the redelivered and queued deliveries, and `tick` when its own tick is a multiple of 5.
- The first invocation of every run carries `start`, at `start_tick`, whatever state the controller was in when the inherited snapshot was taken.

*Example:* a crash `(2210, after_command:7)`. The controller's invocation at 2210 processes commands 1 to 7 and is killed; their effects stay applied. Ticks 2211 and 2212 have no invocation; an event delivered at 2211 waits. At 2213 the controller starts and its first invocation carries `start`, the event queued at 2211, and every event the killed invocation carried, each with a new `attempt`. If the invocation at 2210 had sent only 5 commands and then `done`, it would have been killed on `done` instead and its events redelivered the same way.

**[PROTO-8]** Checkpoint store: a durable JSON key-value store kept by the platform on the controller's behalf.

- It is the only state that survives a kill [PROTO-1]. Every `checkpoint.put` and `checkpoint.delete` is durable as soon as its reply is sent (and, for a command killed by `after_command:<k>`, as soon as it is processed).
- At the start of a scenario the store holds whatever the previous controller version wrote, carried in the snapshot. That content may be inconsistent with the replicas, the sources, or the controller's own assumptions.
- Limits, each checked on `checkpoint.put`, where an over-limit put is `invalid` and has no effect: a key is a string of at most 256 characters (code points); a value is any JSON value whose canonical encoding, `json.dumps(value, sort_keys=True, separators=(",", ":"))` with ASCII escaping, is at most 1 MiB (1,048,576 characters); the total store, the sum over all entries of the UTF-8 byte length of the key plus the canonical length of the value, is at most 64 MiB (67,108,864) after the put.
- Queries and commands on the store are in [PROTO-4] and [PROTO-5].

*Example:* `checkpoint.put` with a 257-character key replies `invalid`, and so does a put whose value is a string of 1,048,575 characters (its canonical encoding adds two quotes); a put of key `"w"` with value `{"seq": 12}` succeeds, and `checkpoint.get` of a key stored with value `null` replies `{"exists": true, "value": null}`.

## Outages (summary of rules defined elsewhere)

- A replica is unavailable at the ticks of its outages [TIME-1]. Replica queries and commands then reply `unavailable` with no effect [PROTO-4], [PROTO-5], and its business requests are `deferred` [BIZ-1].
- When it becomes available again the controller gets a `replica_available` trigger [TIME-2]. Nothing the controller tried to write during the outage was applied; the replica still holds exactly the rows it had when the outage began.
- Ticks while a replica is unavailable are not judged, and every window on it is extended to `R_REC` ticks after the outage ends [TEMP-3].
