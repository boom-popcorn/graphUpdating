"""Optional Redis Streams transport. One consumer owns a dataset/window domain."""
from __future__ import annotations

import json


class RedisStream:
    def __init__(self, url, stream="maritime:events", group="kg-update", consumer="local-1"):
        try:
            import redis
        except ImportError as exc:
            raise RuntimeError("Redis transport requires: python -m pip install -r requirements-stream.txt") from exc
        self.client = redis.Redis.from_url(url, decode_responses=True, socket_timeout=5,
                                           socket_connect_timeout=5)
        self.stream, self.group, self.consumer = stream, group, consumer
        self.client.ping()
        self.redis = redis
        self.pending_cursor = "0-0"

    def ensure_group(self):
        try:
            self.client.xgroup_create(self.stream, self.group, id="0-0", mkstream=True)
        except self.redis.ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    def publish(self, event):
        return self.client.xadd(self.stream, {"event": json.dumps(event, ensure_ascii=False)})

    def read(self):
        # Recover this stable consumer's pending entries before accepting new data.
        cursor = self.pending_cursor if self.pending_cursor is not None else ">"
        result = self.client.xreadgroup(self.group, self.consumer, {self.stream: cursor}, count=1,
                                        block=100 if cursor == ">" else None)
        # Redis may return [(stream, [])] when this consumer has no pending
        # entries; this is distinct from an empty outer response on a new read.
        if not result or not result[0][1]:
            self.pending_cursor = None
            return None
        entry_id, fields = result[0][1][0]
        if self.pending_cursor is not None:
            self.pending_cursor = entry_id
        return entry_id, fields

    def ack(self, ids):
        if ids:
            self.client.xack(self.stream, self.group, *ids)

    def reject(self, entry_id, fields, error):
        # Write the diagnostic before acknowledging poison/late input.
        self.client.xadd(self.stream + ":dead", {"originalId": entry_id,
                         "fields": json.dumps(fields, ensure_ascii=False), "error": str(error)})
        self.ack([entry_id])

    def close(self):
        self.client.close()
