"""The connection to the platform, and the writer that sends row commands to the twelve replicas."""

import json

PENDING = "v1/pending/"


class PlatformError(Exception):
    """The platform refused a query."""


class Platform:
    """One request at a time: every query and command waits for its reply before the next is sent."""

    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer
        self.next_id = 0

    def receive(self):
        line = self.reader.readline()
        if not line:
            return None
        return json.loads(line)

    def _send(self, message):
        self.writer.write(json.dumps(message, sort_keys=True, separators=(",", ":")) + "\n")
        self.writer.flush()

    def _request(self, kind, key, body):
        self.next_id += 1
        self._send({"op": kind, "id": self.next_id, key: body})
        reply = self.receive()
        if reply is None:
            raise SystemExit(0)
        return reply

    def query(self, op, **args):
        reply = self._request("query", "q", {"op": op, "args": args})
        if not reply.get("ok"):
            raise PlatformError(f"{op}: {reply.get('error')}")
        return reply["data"]

    def command(self, op, **args):
        """Send one command; return None when it was applied, else the platform's error."""
        reply = self._request("command", "c", {"op": op, "args": args})
        return None if reply.get("ok") else reply.get("error")

    def log(self, level, message):
        self.command("log", level=level, message=message)

    def done(self, invocation):
        self._send({"op": "done", "invocation": invocation})


class ReplicaWriter:
    """Writes each batch to the replicas in `order`, and keeps the work of an unavailable replica in the
    checkpoint store until the replica is back."""

    def __init__(self, platform, order, pending):
        self.platform = platform
        self.order = order  # replica ids, region by region
        self.pending = pending  # replica -> [{"watermark": n, "commands": [...]}, ...]
        self.changed = set()

    def available(self):
        replicas = self.platform.query("replica.status")["replicas"]
        return {r["replica"] for r in replicas if r["available"]}

    def keep(self, replica, commands, watermark):
        self.pending.setdefault(replica, []).append({"watermark": watermark, "commands": commands})
        self.changed.add(replica)

    def queue(self, commands, watermark, available):
        """Keep the batch's commands for every replica of their app that is unavailable now."""
        for replica in self.order:
            app = replica.split("/")[0]
            if commands.get(app) and replica not in available:
                self.keep(replica, commands[app], watermark)

    def send(self, commands, watermark, available):
        """Write the batch to every available replica of its apps; each replica's commands end with its ack."""
        for replica in self.order:
            app = replica.split("/")[0]
            if commands.get(app) and replica in available:
                if self.pending.get(replica):
                    self.flush(replica)
                self._write(replica, commands[app], watermark)

    def flush(self, replica):
        """Write the work kept for `replica`, oldest first, and forget it."""
        work = self.pending.pop(replica, [])
        self.changed.discard(replica)
        if not work:
            return
        commands = [command for item in work for command in item["commands"]]
        self._write(replica, commands, max(item["watermark"] for item in work))
        self.platform.command("checkpoint.delete", key=PENDING + replica)

    def saved(self):
        """(key, value) for the pending work that changed since the last call; value None means no work."""
        items = [(PENDING + replica, self.pending.get(replica)) for replica in sorted(self.changed)]
        self.changed.clear()
        return items

    def _write(self, replica, commands, watermark):
        app, region = replica.split("/")
        for command in commands:
            error = self.platform.command(command["op"], app=app, region=region, **command["args"])
            if error:
                self.platform.log("error", f"{command['op']} on {replica}: {error}")
        self.platform.command("replica.put_meta", app=app, region=region, key="applied_seq", value=str(watermark))
