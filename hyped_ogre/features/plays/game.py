"""Deterministic campaign replay. Story data never executes as code."""

from __future__ import annotations

import hashlib
import io
import json
import secrets
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

PACK_SHA256 = "e713ec3a20a35b51bd2414eeac22fde2852396750ab117c19b86e6d3bf9e44d5"
STOCK = {2: (4, 4, 4), 10: (4, 4, 3), 18: (3, 2, 5)}
SKILLS = (6, 14, 22)


def check_pack(content: bytes):
    if hashlib.sha256(content).hexdigest() != PACK_SHA256:
        raise ValueError("Use the original Hyped-Last-Kodo.zip from the test kit.")


class Pack:
    def __init__(self, path: Path):
        self.path = path
        check_pack(path.read_bytes())
        with zipfile.ZipFile(path) as archive:
            self.data = json.loads(archive.read("story.json"))

    def image(self, name):
        with zipfile.ZipFile(self.path) as archive:
            return io.BytesIO(archive.read(name))


@dataclass
class Game:
    data: dict = field(repr=False)
    path: str = ""
    gold: int = 6
    gear: list[int] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    roll: int | None = None
    odds: int = 0
    last: str = ""
    last_title: str = ""
    recent: int | None = None

    @classmethod
    def restore(cls, data, path, roll):
        game = cls(data)
        for n, vote in enumerate(path, 1):
            game.play(vote, roll if n == 15 else None)
        return game

    @property
    def done(self):
        return len(self.path) == 28

    @property
    def hit(self):
        return self.roll is not None and self.roll > 100 - self.odds

    def resolve(self, index, facts):
        # An internal node contains [fact name, child for 0, child for 1, ...].
        nodes = self.data["nodes"]
        node = nodes[index]
        while isinstance(node, list):
            name = node[0]
            condition = name in facts and facts[name]
            node = nodes[node[1 + int(condition)]]
        return node

    def facts(self):
        facts = {f"{n}{v}": True for n, v in enumerate(self.path, 1)}
        facts.update(gold=min(5, self.gold), hit=self.hit)
        for idx in self.gear:
            facts["has" + self.data["items"][idx]] = True
        for key, root in self.data["flags"].items():
            facts[key] = self.resolve(root, facts)
        return facts

    def page(self):
        f = self.facts()
        if not self.done:
            return self.resolve(self.data["roots"][len(self.path)], f)
        policy, road, closing = [self.resolve(i, f) for i in self.data["finish"]]
        consequences = [self.resolve(i, f) for i in self.data["epilogue"]]
        consequences.append(f"{self.gold}g goes into the winter fund.")
        return {
            "id": self.data["lastIDs"][policy + "|" + road],
            "title": policy,
            "story": " ".join(filter(None, consequences)) + "\n\n" + closing,
            "portrait": "Ogre",
            "options": {},
        }

    def play(self, vote, roll=None):
        if self.done:
            raise ValueError("Campaign complete")
        page = self.page()
        if vote not in page["options"]:
            raise ValueError("Unavailable choice")
        n = len(self.path) + 1
        title, result = page["options"][vote]
        if n == 15 and vote == "B":
            if not isinstance(roll, int) or not 1 <= roll <= 100:
                raise ValueError("Missing d100")
            self.roll, self.odds = roll, page["odds"]
            outcome = (
                "The butcher drops. All four hit the ground. One asks if anyone’s seen his other boot."
                if self.hit
                else "The flash runs down the iron. When the smoke clears, no one gets up."
            )
            result = f"Ogre rolls **{roll}/100**. Need {101 - self.odds}+. {outcome}"
        self.recent = None
        if n in STOCK and vote != "D":
            pos = 2 if vote == "E" else "ABC".index(vote)
            self.recent = list(STOCK).index(n) * 3 + pos
            self.gear.append(self.recent)
            if vote != "E":
                self.gold -= STOCK[n][pos]
        if n in SKILLS:
            self.skills.append(title)
        if n == 4 and self.path[2] == "B":
            self.gold += 3
        if n == 9 and vote == "B":
            self.gold += 2
        if n == 12:
            self.gold += 3
        if n == 19 and vote == "D":
            self.gold -= 4
        if n == 25 and vote == "D":
            self.gold -= (
                2
                if self.path[8] == "A" and (self.path[5] == "A" or self.path[1] == "B")
                else 4
            )
        if n == 12 and vote == "A" and self.path[8] == "B" and 5 in self.gear:
            self.gear.remove(5)
        if vote == "C":
            if n in (5, 19, 26):
                self.gear.remove({5: 0, 19: 6, 26: 8}[n])
            if (n == 15 and self.path[13] == "B") or (n == 25 and page.get("charge")):
                self.gear.remove(3)
            if n == 20 and (self.path[7] != "A" or self.path[9] == "E"):
                self.gear.remove(7)
        self.path += vote
        self.last, self.last_title = result, title

    def cast(self, vote):
        roll = (
            secrets.randbelow(100) + 1 if len(self.path) == 14 and vote == "B" else None
        )
        self.play(vote, roll)

    def inventory(self):
        return self.data["bags"]["".join(map(str, self.gear))]


@dataclass
class Ballot:
    """A solo test closes on one vote. A guild ballot waits for its deadline."""

    options: str
    deadline: float | None = None
    votes: dict[int, str] = field(default_factory=dict)

    def vote(self, user, choice, now):
        if choice not in self.options or self.closed(now):
            raise ValueError("Unavailable vote")
        self.votes[user] = choice

    def closed(self, now):
        return bool(self.votes) if self.deadline is None else now >= self.deadline

    def leaders(self, now):
        if not self.closed(now) or not self.votes:
            return []
        counts = {v: list(self.votes.values()).count(v) for v in self.options}
        return [v for v in self.options if counts[v] == max(counts.values())]
