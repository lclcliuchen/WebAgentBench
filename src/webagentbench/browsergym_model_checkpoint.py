"""Durable ordered decisions for an interrupted sealed BrowserGym model run."""

from .browser import _digest, _remaining
from .browser_episode import _name
from .browser_policy_usage import _TokenUsage
from .model import fingerprint, json_text, load_json
from .store import _LeasedStore

_APPLICATION_ID = 0x41474D43  # AGMC
_VERSION = 1


class _DecisionCheckpoint(_LeasedStore):
    def __init__(self, path):
        super().__init__(path, create=True)
        self.connection.execute("PRAGMA busy_timeout = 0")
        self.connection.execute("PRAGMA synchronous = FULL")

    def initialize(self, binding, max_calls):
        self.binding = binding
        self.max_calls = max_calls
        with self._transaction(write=True):
            identity = self._format()
            if (
                identity == (0, 0)
                and self.connection.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone()
                is None
            ):
                self.connection.execute(
                    "CREATE TABLE checkpoint (id INTEGER PRIMARY KEY CHECK (id = 1), "
                    "binding TEXT NOT NULL, accepted INTEGER NOT NULL CHECK (accepted >= 0))"
                )
                self.connection.execute(
                    "CREATE TABLE decisions (position INTEGER PRIMARY KEY CHECK (position >= 0), "
                    "request_id TEXT NOT NULL UNIQUE CHECK (length(request_id) = 64), "
                    "action_id TEXT CHECK (length(action_id) <= 128), "
                    "usage TEXT NOT NULL CHECK (length(usage) <= 256), checksum TEXT NOT NULL)"
                )
                self.connection.execute("INSERT INTO checkpoint VALUES (1, ?, 0)", (self.binding,))
                self.connection.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
                self.connection.execute(f"PRAGMA user_version = {_VERSION}")
            elif identity != (_APPLICATION_ID, _VERSION):
                raise ValueError("File is not a supported BrowserGym model checkpoint")
            accepted = self._accepted()
            rows = self.connection.execute(
                "SELECT * FROM decisions ORDER BY position LIMIT ?", (self.max_calls + 1,)
            ).fetchall()
            if len(rows) != accepted:
                raise ValueError("BrowserGym model checkpoint lost part of its decision sequence")
            for index, row in enumerate(rows):
                self._decode(index, row)

    def _accepted(self):
        header = self.connection.execute(
            "SELECT binding, accepted FROM checkpoint WHERE id = 1"
        ).fetchone()
        if header is None or header["binding"] != self.binding:
            raise ValueError("BrowserGym model checkpoint belongs to another workload or runtime")
        count = header["accepted"]
        if type(count) is not int or not 0 <= count <= self.max_calls:
            raise ValueError("BrowserGym model checkpoint exceeds its model call budget")
        return count

    def _checksum(self, index, request_id, action_id, usage):
        return fingerprint([self.binding, index, request_id, action_id, usage])

    def _decode(self, index, row):
        request_id = _digest(row["request_id"], "Checkpoint model request ID")
        action_id = row["action_id"]
        if action_id is not None:
            _name(action_id, "Checkpoint model action ID")
        usage = _TokenUsage.from_dict(load_json(row["usage"]))
        if (
            index != row["position"]
            or row["checksum"] != self._checksum(index, request_id, action_id, row["usage"])
            or row["usage"] != json_text(None if usage is None else usage.to_dict())
        ):
            raise ValueError("BrowserGym model checkpoint contains an invalid decision")
        return action_id, usage

    def resolve(self, request, deadline, predict):
        index, request_id = request.call_index, request.id
        # A dedicated writer transaction covers prediction and publication. Other
        # processes cannot issue the same outstanding request through this file.
        with self._transaction(write=True):
            _remaining(deadline)
            accepted = self._accepted()
            if not 0 <= index < self.max_calls or index > accepted:
                raise ValueError("BrowserGym model checkpoint received a call out of order")
            if index < accepted:
                row = self.connection.execute(
                    "SELECT * FROM decisions WHERE position = ?", (index,)
                ).fetchone()
                if row is None or row["request_id"] != request_id:
                    raise ValueError(
                        "BrowserGym model checkpoint differs from the observed request sequence"
                    )
                return self._decode(index, row)
            action_id, usage = predict(request, deadline)
            details = json_text(None if usage is None else usage.to_dict())
            self.connection.execute(
                "INSERT INTO decisions VALUES (?, ?, ?, ?, ?)",
                (
                    index,
                    request_id,
                    action_id,
                    details,
                    self._checksum(index, request_id, action_id, details),
                ),
            )
            self.connection.execute("UPDATE checkpoint SET accepted = accepted + 1 WHERE id = 1")
            return action_id, usage

    def finish(self, completed):
        with self._transaction():
            if completed != self._accepted():
                raise ValueError(
                    "BrowserGym model run ended before replaying its checkpoint decisions"
                )
