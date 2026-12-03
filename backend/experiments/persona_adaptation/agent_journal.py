"""Offline durable event replay. The file adapter is for synthetic data only."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from experiments.persona_adaptation.adaptive_bandit import Ledger, Feedback, Delivery


class Replay:
    def __init__(self):
        self.ledger = Ledger(.1, .1, 0., minimum=4)
        self.approvals = {}
        self.segments = {}

    def apply(self, event):
        ledger = self.ledger
        kind = event["kind"]
        pair = tuple(event["pair"])
        key = event.get("decision")
        time = event.get("time", 0)
        if kind == "consent":
            ledger.consent(pair,event["allowed"])
            if not event["allowed"]:
                self.approvals = {k:v for k,v in self.approvals.items() if v[0] != pair}
                self.segments = {k:v for k,v in self.segments.items() if k in self.approvals}
            return True
        if kind == "decision":
            return ledger.select(key,pair,set(event["labels"]),event["count"],event["allowed"],
                                 event["prior"],event["model"],time)
        row = ledger.decisions.get(key)
        if row is None or row["pair"] != pair or pair not in ledger.permitted or time < row["time"]:
            return False
        if kind == "approve":
            if (event["actor"] != pair[1] or event["digest"] == "" or key in self.approvals
                    or key in ledger.deliveries):
                return False
            if not 1 <= event["segments"] <= 3:
                return False
            self.approvals[key] = pair,event["digest"],time,event["segments"]
            self.segments[key] = (0,time)
            return True
        if kind == "abandon":
            return ledger.deliver(Delivery(key,pair,"abandoned",time))
        if kind == "segment":
            approval = self.approvals.get(key)
            if (not approval or approval[:2] != (pair,event["digest"]) or time < approval[2]
                    or key in ledger.deliveries or event["index"] != self.segments[key][0]
                    or time < self.segments[key][1]
                    or event["index"] >= approval[3]):
                return False
            final = event["index"]+1 == approval[3]
            if final and not ledger.deliver(Delivery(key,pair,"delivered",time)):
                return False
            self.segments[key] = (event["index"]+1,time)
            return True
        if kind == "feedback":
            return ledger.observe(Feedback(event["id"],key,pair,event["action"],event["outcome"],
                                           event["source"],time))
        raise ValueError("unknown event")


class EventJournal:
    def __init__(self, path=None):
        self.path = Path(path) if path else None
        self.state = Replay()
        self.events = []

    @contextmanager
    def _locked(self):
        with self.path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            yield

    def _read(self):
        return json.loads(self.path.read_text()) if self.path.exists() else []

    def _write(self, events):
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent, delete=False) as temp:
            name = temp.name
            json.dump(events,temp,ensure_ascii=False,allow_nan=False)
            temp.flush()
            os.fsync(temp.fileno())
        try:
            os.replace(name,self.path)
            directory = os.open(self.path.parent,os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            if os.path.exists(name):
                os.unlink(name)

    @staticmethod
    def rebuild(events):
        state = Replay()
        for event in events:
            if not state.apply(event):
                raise ValueError("invalid previously committed event")
        return state

    def append(self, event):
        if self.path is None:
            result = self.state.apply(event)
            if result:
                self.events.append(event)
            return result
        with self._locked():
            events = self._read()
            state = self.rebuild(events)
            result = state.apply(event)
            if result:
                self._write([*events,event])
            self.state = state
            return result

    def restore(self):
        if self.path is None:
            return self.rebuild(self.events)
        with self._locked():
            return self.rebuild(self._read())
