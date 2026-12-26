"""Conservative local deadline. No progress receipt means no extension."""

from dataclasses import dataclass
from datetime import datetime


@dataclass
class LeaseWindow:
    attempt: str
    deadline: float
    budget: float
    confirmed_until: datetime

    @classmethod
    def start(cls, sent, reply, budget_seconds):
        # Retransmissions use the first send instant for this operation key.
        budget = sent + budget_seconds
        return cls(reply["attempt"], min(budget, sent + reply["window_ms"]/1000), budget,
                   datetime.fromisoformat(reply["until"]))

    def confirm(self, sent, now, reply):
        if (reply.get("attempt") != self.attempt or type(reply.get("window_ms")) is not int
                or reply["window_ms"] <= 0 or now >= self.deadline or sent > now):
            return False
        until = datetime.fromisoformat(reply["until"])
        if until <= self.confirmed_until:
            return False
        self.confirmed_until = until
        self.deadline = max(self.deadline, min(self.budget, sent + reply["window_ms"]/1000))
        return self.active(now)

    def active(self, now):
        return now < min(self.deadline, self.budget)
