"""Incremental low-speed segments; only the stream writer mutates this state."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json

from .text import timestamp


class LowSpeedSegments:
    def __init__(self, state=None, idle_seconds=30.):
        if idle_seconds <= 0:
            raise ValueError("behavior idle timeout must be positive")
        self.state = deepcopy(state or {})
        self.idle_seconds = idle_seconds

    def feed(self, raw, ontology):
        subject = raw["vesselId"]
        previous = self.state.get(subject, {})
        threshold = ontology.rules.get("R1", {}).get("when", {}).get("speedLessThan", 5)
        # Prefer AIS. Radar is a fallback, not a second distance accumulator.
        moving = [o for o in raw["observations"] if "speedKn" in o]
        source = "AIS" if any(o["source"] == "AIS" for o in moving) else "Radar"
        observations = sorted((o for o in moving if o["source"] == source),
                              key=lambda o: (timestamp(o["timestamp"]), o["id"]))
        for item in observations:
            instant = timestamp(item["timestamp"]).timestamp()
            if instant <= previous.get("lastEventTs", float("-inf")):
                continue  # Overlapping windows and reordered old points cannot count twice.
            segment = previous.get("segment")
            gap = instant - previous.get("lastEventTs", instant)
            if (gap > self.idle_seconds or not raw["areaSensitive"] or item["speedKn"] >= threshold
                    or segment and (segment["source"] != source or segment["areaId"] != raw["areaId"]
                                    or segment["speedThreshold"] != threshold)):
                segment = None
            if raw["areaSensitive"] and item["speedKn"] < threshold:
                if segment is None:
                    segment = {"id": "SEG-" + hashlib.sha256(f"{subject}|{item['id']}".encode()).hexdigest()[:24],
                               "start": item["timestamp"], "end": item["timestamp"],
                               "startTs": instant, "source": source, "areaId": raw["areaId"],
                               "speedThreshold": threshold, "distanceNm": 0., "sampleCount": 0,
                               "minimumConfidence": item["confidence"], "alerted": False,
                               "firstObservation": deepcopy(item), "evidenceDigest": ""}
                # The first point's incoming leg precedes the segment and is excluded.
                if segment["sampleCount"]:
                    segment["distanceNm"] += float(item.get("segmentDistanceNm", 0))
                segment["sampleCount"] += 1
                segment["end"] = item["timestamp"]
                segment["durationSeconds"] = instant - segment["startTs"]
                segment["minimumConfidence"] = min(segment["minimumConfidence"], item["confidence"])
                segment["lastObservation"] = deepcopy(item)
                segment["evidenceDigest"] = hashlib.sha256((segment["evidenceDigest"] +
                    json.dumps(item, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()
            previous = {"lastEventTs": instant, "segment": segment}
        end = timestamp(raw["streamWindow"]["end"]).timestamp()
        if previous and end - previous["lastEventTs"] > self.idle_seconds:
            previous["segment"] = None
        if previous:
            self.state[subject] = previous
        segment = previous.get("segment")
        if segment:
            return deepcopy(segment)
        return None

    def mark_alerted(self, subject, segment_id):
        segment = self.state.get(subject, {}).get("segment")
        if segment and segment["id"] == segment_id:
            segment["alerted"] = True
