"""Explain one unit's matching history from a run's journals, without calling a model.

A unit's story has one round per paper insertion. In its own paper the unit is the new
unit: it gets a shortlist, Jev yes/no scores and its own ranked pick, and existing
groups pick among the new units. In later papers its group is an existing group that
new units score, that picks among them, and that fan-in or recovery can merge. Every
row names the journal event or attempt it came from.
"""

import re
from collections import Counter, defaultdict

from ..files import read_json

YES = 0.5  # Jev's has_match gate: a score at or below this is a no (jev_selection.choose).
# "This paragraph (or pair) ..." says nothing; a group's name starts at its verb.
ROLE_OPENING = r"^(This|These|The) (sub)?(section|paragraph|passage)s?( \([^)]*\))?,?\s+"
GROUP_FIELDS = ("node_id", "source_id", "target_id", "source_node_id", "target_node_id")


def unit_key(paper_id, unit_id):
    return f"unit:{paper_id}:{unit_id}"


def is_group(value):
    return isinstance(value, str) and "-group-" in value


def paper_texts(revision):
    """Titles, text and role statements from the exported dataset, when the run has one."""
    folder = revision / "dataset"
    if not (folder / "manifest.json").is_file():
        return {}
    units = {}
    for entry in read_json(folder / "manifest.json"):
        paper = read_json(folder / entry["file"])
        for unit in paper.get("sections", []) + paper.get("paragraphs", []):
            units[(paper["paper_id"], unit["id"])] = unit
    return units


class Replay:
    """One pass over the events: which units sat in which group at every step."""

    def __init__(self, events, texts=None):
        self.texts = texts or {}  # (paper_id, unit_id) -> exported unit, for titles
        self.papers = {}  # paper_index -> (paper_id, title)
        self.units = {}  # (paper_id, unit_id) -> {"level", "paper_index"}
        self.roles = {}  # (paper_id, unit_id) -> latest membership role
        self.members = {}  # node -> [(paper_id, unit_id)]; merged nodes keep their last list
        self.group_roles = {}  # node -> latest group role statement
        self.role_history = defaultdict(list)  # node -> every role statement, oldest first
        self.fan_in = {}  # unit -> direction of the fan-in that moved it
        self.recovered = set()  # units moved by singleton recovery (re-representation)
        self.split = defaultdict(list)  # section -> section groups its subsections went to
        self.rescued = {}  # paragraph -> section group its rescued subsection went to
        self.labels = []  # per event: {node: members label} just before the event applied
        self.homes = defaultdict(list)  # unit -> [(event index, node)] in order
        for i, e in enumerate(events):
            if e["action"] == "paper_added":
                self.papers[e["paper_index"]] = (e["paper_id"], e.get("title") or e["paper_id"])
            self.labels.append({n: self.label(n) for n in self.named(e) if n in self.members})
            joined = []
            if e["action"] in ("node_created", "member_added"):
                joined = [e["member"]]
                if e["action"] == "node_created":
                    self.members[e["node_id"]] = []
                self.members[e["node_id"]].extend((m["paper_id"], m["unit_id"]) for m in joined)
                node = e["node_id"]
            elif e["action"] == "node_merged":
                moved = self.members.get(e["source_node_id"], [])
                self.members[e["target_node_id"]] = self.members[e["target_node_id"]] + moved
                node = e["target_node_id"]
                roles = {(m["paper_id"], m["unit_id"]): m for m in e.get("members", [])}
                joined = [roles.get(k, {"paper_id": k[0], "unit_id": k[1]}) for k in moved]
                if "rerepresentation" in e.get("reason", ""):
                    self.recovered.update(moved)
            elif e["action"] == "role_statement_generated":
                self.group_roles[e["node_id"]] = e["role_statement"]
                self.role_history[e["node_id"]].append(e["role_statement"])
            elif e["action"].endswith("fan_in_added"):
                self.fan_in[(e["paper_id"], e["unit_id"])] = e.get("direction")
            elif e["action"] in ("member_removed", "node_removed"):
                # A rescued subsection's paragraph leaves; it is placed again later.
                key = (e["member"]["paper_id"], e["member"]["unit_id"])
                self.members[e["node_id"]] = [m for m in self.members[e["node_id"]] if m != key]
                for marks in (self.fan_in, self.roles):
                    marks.pop(key, None)
                self.recovered.discard(key)
            elif e["action"] == "subsection_unassigned":
                # A reverted rescue: the subsection's paragraphs went back home.
                key = (e["paper_id"], e["section_id"])
                if e["node_id"] in self.split.get(key, []):
                    self.split[key].remove(e["node_id"])
                    if not self.split[key]:
                        del self.split[key]
                prefix = e["subsection_id"] + ".p"
                for key in [k for k in self.rescued if k[1].startswith(prefix)]:
                    del self.rescued[key]
            elif e["action"] == "subsection_reassigned":
                sub = e["subsection"]
                if e["node_id"] not in self.split[(sub["paper_id"], sub["section_id"])]:
                    self.split[(sub["paper_id"], sub["section_id"])].append(e["node_id"])
                for paragraph in sub["paragraph_ids"]:
                    self.rescued[(sub["paper_id"], paragraph)] = e["node_id"]
            for m in joined:
                key = (m["paper_id"], m["unit_id"])
                self.units.setdefault(key, {"level": e["level"] if "level" in e else None})
                self.units[key].setdefault("paper_index", e["paper_index"])
                if m.get("membership_role"):
                    self.roles[key] = m["membership_role"]
                self.homes[key].append((i, node))
        # node_merged events carry no level; take it from the group id.
        for key, info in self.units.items():
            info["level"] = info["level"] or self.homes[key][0][1].split("-group-")[0]

    @staticmethod
    def named(e):
        names = [e.get(k) for k in GROUP_FIELDS + ("source_group_id", "absorbed_group_id")]
        for scores in (e.get("pair_scores"), e.get("probabilities")):
            names += list(scores or {})
        for step in ("first", "reask"):  # close calls
            names += list((e.get(step) or {}).get("probabilities") or {})
        names += (e.get("kept") or []) + (e.get("candidate_ids") or [])
        return {n for n in names if is_group(n)}

    def paper_of(self, paper_id):
        return next((k for k, (p, _) in self.papers.items() if p == paper_id), "?")

    def title(self, paper_id, unit_id):
        """A section's heading without its number; paragraphs have no title."""
        if ".p" in unit_id:
            return ""
        title = self.texts.get((paper_id, unit_id), {}).get("title") or ""
        return re.sub(r"^(\d+(\.\d+)*|[A-Z](\.\d+)+|[A-Z]\.)\.?\s+", "", title).strip()

    def unit_label(self, paper_id, unit_id):
        """`P2 s0002.p0008`, or `P2 Related Work` for a titled section."""
        return f"P{self.paper_of(paper_id)} {self.title(paper_id, unit_id) or unit_id}"

    def name(self, node, words=8):
        """A group's plain name: its shared section heading, else its role, never its hash."""
        members = self.members.get(node, [])
        if len(members) == 1:
            return self.unit_label(*members[0])
        titles = Counter(t for t in (self.title(*m) for m in members) if t)
        if titles:
            return titles.most_common(1)[0][0]
        role = re.sub(ROLE_OPENING, "", self.group_roles.get(node, ""))
        cut = role.split()
        if cut:
            return " ".join(cut[:words]).rstrip(",.;:") + ("..." if len(cut) > words else "")
        return self.unit_label(*members[0]) if members else node

    def label(self, node):
        """`"Related Work" group (3)`, or the unit itself for a group of one."""
        members = self.members.get(node, [])
        if len(members) == 1:
            return self.name(node)
        return f'"{self.name(node)}" group ({len(members)})'

    def status(self, key):
        """How a unit came to sit in its final group, in one word."""
        if len(self.members.get(self.where(key), [])) == 1:
            return "alone"
        if self.roles.get(key) == "fan_in" or key in self.fan_in:
            return "moved_in" if self.fan_in.get(key) == "group_to_new" else "fan_in"
        return "recovered" if key in self.recovered else "matched"

    def node_at(self, key, index):
        """The group holding a unit just before event `index`."""
        node = None
        for i, n in self.homes[key]:
            if i >= index:
                break
            node = n
        return node

    def where(self, key):
        return self.homes[key][-1][1]


def ranking(attempt):
    """Jev's gate score and ranked probabilities from one attempt, keyed by graph id."""
    out = {}
    for call in (attempt or {}).get("raw_response", {}).get("jev", {}).get("calls", []):
        answers = (call.get("response") or {}).get("answers", {})
        labels = call.get("option_ids") or {}
        if "has_match" in answers:
            out["gate"] = answers["has_match"].get("noul")
        if "match" in answers:
            probs = answers["match"].get("probabilities", {})
            out["probabilities"] = {labels.get(k, k): v for k, v in probs.items()}
    return out


def top(probabilities, name, n=2):
    best = sorted(probabilities.items(), key=lambda x: -x[1])[:n]
    return " vs ".join(f"{name(k)} {v:.2f}" for k, v in best)


class Story:
    def __init__(self, trace, paper_id, unit_id):
        self.events, self.attempts, self.replay = trace.events, trace.attempts, trace.replay
        self.key = (paper_id, unit_id)
        if self.key not in self.replay.units:
            raise KeyError(unit_key(paper_id, unit_id))
        self.level = self.replay.units[self.key]["level"]
        self.paper_index = self.replay.units[self.key]["paper_index"]

    def name(self, value, i):
        """A readable label for a group or a unit id, as it stood at event i."""
        if value is None:
            return "no match"
        if is_group(value):
            return self.replay.labels[i].get(value) or self.replay.label(value)
        e = self.events[i]
        paper = e.get("unit_paper_id") or self.replay.papers[e["paper_index"]][0]
        return self.replay.unit_label(paper, value)

    def is_me(self, e, i, value):
        """Whether a value in event i names this unit, or the group holding it then."""
        if not value:
            return False
        if is_group(value):
            return value == self.replay.node_at(self.key, i)
        # A bare unit id belongs to the paper being inserted, except for moved units.
        paper = e.get("unit_paper_id") or self.replay.papers[e["paper_index"]][0]
        return (paper, value) == self.key

    def about_me(self, e):
        """Events that move this unit itself, as opposed to its group."""
        if e["action"].startswith("subsection_"):
            sub = e.get("subsection") or e
            return self.key[0] == sub["paper_id"] and self.key[1] in (
                sub["section_id"],
                *sub["paragraph_ids"],
            )
        members = [e.get("member") or {}, *e.get("members", [])]
        if any((m.get("paper_id"), m.get("unit_id")) == self.key for m in members):
            return True
        return e["action"].endswith("fan_in_added") and (e["paper_id"], e["unit_id"]) == self.key

    def mine(self, e, i):
        if self.about_me(e):
            return True  # Subsection events reach both its section and its paragraphs.
        if e.get("level", self.level) != self.level:
            return False
        if e["action"].endswith("fan_in_added"):
            return False  # another unit's fan-in; its member_added/node_merged names the group
        if any(self.is_me(e, i, e.get(f)) for f in GROUP_FIELDS + ("source_group_id",)):
            return True
        options = [*(e.get("pair_scores") or {}), *(e.get("candidate_ids") or [])]
        return e["action"] == "match_recorded" and any(self.is_me(e, i, k) for k in options)

    def sentence(self, e, i):
        a = e["action"]

        def n(x):
            return self.name(x, i)

        if a == "shortlisted":
            kept = len(e.get("kept", []))
            return f"Shortlist kept {kept} of {e.get('candidate_count')} groups for yes/no."
        if a == "pair_scored":
            verdict = "yes" if e["score"] > YES else "no"
            return f"Jev yes/no {e['score']:.2f} ({verdict}): {n(e['source_id'])} → {n(e['target_id'])}"
        if a == "match_recorded":
            who = "This unit" if self.is_me(e, i, e["source_id"]) else n(e["source_id"])
            later = " (recovery)" if "singleton" in e["direction"] else ""
            return f"{who} picked {n(e.get('target_id'))}{later}"
        if a == "close_call":
            text = f"Close call {e['outcome']} (margin {e['margin']}): {top(e['first']['probabilities'], n)}"
            if e.get("reask"):
                text += "; re-ask: " + top(e["reask"]["probabilities"], n)
            return text
        if a == "node_created":
            return "Started a new group of one."
        if a == "member_added":
            m = e["member"]
            role = m.get("membership_role") or "core"
            return f"{m['paper_id']}:{m['unit_id']} joined {n(e['node_id'])} as {role}."
        if a == "node_merged":
            reason = e.get("reason", "").replace("_", " ")
            return f"{n(e['source_node_id'])} merged into {n(e['target_node_id'])} ({reason})."
        if a.endswith("fan_in_added"):
            me = (e["paper_id"], e["unit_id"]) == self.key
            who = "this unit" if me else self.replay.unit_label(e["paper_id"], e["unit_id"])
            Who = who[0].upper() + who[1:]
            beside = self.replay.unit_label(e["paper_id"], e["reciprocal_unit_id"])
            checked = (
                f" Jev checked that it fits there: yes ({e['check_score']:.2f})."
                if e.get("check_score") is not None
                else ""
            )
            if e.get("direction") == "group_to_new":
                return (
                    f"Reverse fan-in: {who}'s group picked new unit {n(e.get('selected_unit_id'))}, "
                    f"which joined {n(e['node_id'])}. {Who} sits right next to {beside}, already "
                    "in that group, so it moved in too."
                    + (checked or " Its own yes/no was not checked.")
                )
            return (
                f"Fan-in: {who} picked {n(e['node_id'])} one-way. {Who} sits right next to "
                f"{beside}, a mutual member there, so it joined too." + checked
            )
        if a in ("fan_in_checked", "fan_in_blocked"):
            moving = [(m["paper_id"], m["unit_id"]) for m in e.get("members", [])]
            who = (
                "it"
                if self.key in moving
                else ", ".join(self.replay.unit_label(*m) for m in moving) or n(e["source_id"])
            )
            group = n(e["target_id"])
            if a == "fan_in_blocked":
                return (
                    f"Fan-in blocked: Jev said no ({e['score']:.2f}) when asked whether "
                    f"{who} fits {group}."
                )
            verdict = "yes" if e["score"] > YES else "no"
            return f"Fan-in check: Jev yes/no {e['score']:.2f} ({verdict}) for {who} → {group}"
        if a == "subsection_rescue_checked":
            sub = e["subsection_id"].rsplit(".", 1)[-1]
            count = f"{len(e['matched_ids'])} of {len(e['paragraph_ids'])} paragraphs"
            if not e["triggered"]:
                return f"Subsection {sub}: {count} matched, at least half, so it stayed."
            asked = (
                f"Subsection {sub} had only {count} matched, so it asked as one unit whether "
                "it belongs to another section group"
            )
            if e.get("outcome") == "reassigned":
                return f"{asked}: it picked {n(e['target_group_id'])}."
            if e.get("outcome") == "stayed":
                return f"{asked}: its own section's group fit best, so it stayed."
            if e.get("outcome") == "no_candidates":
                return f"{asked}, but no other section group spans papers yet."
            return f"{asked}: none fit, so nothing changed."
        if a == "subsection_reassigned":
            sub = e["subsection"]
            if not self.about_me(e):
                section = self.replay.unit_label(sub["paper_id"], sub["section_id"])
                return (
                    f"{section}'s subsection {sub['subsection_id'].rsplit('.', 1)[-1]} moved into "
                    f"{n(e['node_id'])}; its paragraphs are matched there."
                )
            return (
                f"Subsection {sub['subsection_id'].rsplit('.', 1)[-1]} moved to {n(e['node_id'])}; "
                f"its paragraphs are matched again there. The section stays in "
                f"{n(sub['from_group_id'])}."
            )
        if a == "subsection_rescue_reverted":
            sub = e["subsection_id"].rsplit(".", 1)[-1]
            return (
                f"Subsection {sub}'s move to {n(e['target_group_id'])} was undone: "
                f"{e['grouped_after']} of its paragraphs were grouped there, against "
                f"{e['grouped_before']} before."
            )
        if (
            a in ("member_removed", "node_removed")
            and e.get("reason") == "subsection_rescue_reverted"
        ):
            m = e["member"]
            return (
                f"{self.replay.unit_label(m['paper_id'], m['unit_id'])} left {n(e['node_id'])}: "
                "its subsection's move was undone."
            )
        if a in ("member_removed", "node_removed"):
            m = e["member"]
            return (
                f"{self.replay.unit_label(m['paper_id'], m['unit_id'])} left {n(e['node_id'])}: "
                "its subsection moved to another section group."
            )
        if a == "projected_edge_ignored":
            return (
                f"{n(e['source_group_id'])} picked {n(e['selected_unit_id'])}, but that unit "
                f"went to {n(e['absorbed_group_id'])}."
            )
        if a == "role_statement_generated":
            who = "Claude rewrote" if e.get("attempt_id") else "Copied from the member:"
            return f"Group role ({who}) {e['role_statement']}"
        if a == "node_reparented":
            return f"Moved under section group {e['parent_id']}."
        return a.replace("_", " ")

    def pick(self, e, i):
        ranked = ranking(self.attempts.get(e.get("attempt_id")))
        options = sorted((ranked.get("probabilities") or {}).items(), key=lambda x: -x[1])
        return dict(
            direction=e["direction"],
            chooser=self.name(e["source_id"], i),
            picked=self.name(e.get("target_id"), i),
            picked_me=self.is_me(e, i, e.get("target_id")),
            attempt_id=e.get("attempt_id"),
            event_id=e["event_id"],
            gate=ranked.get("gate"),
            my_p=next(
                (v for k, v in options if self.is_me(e, i, k)),
                None,
            ),
            ranking=[dict(label=self.name(k, i), p=v) for k, v in options],
            yes_scores=[
                dict(label=self.name(k, i), score=v)
                for k, v in sorted((e.get("pair_scores") or {}).items(), key=lambda x: -x[1])
            ],
        )

    def rounds(self):
        rounds = defaultdict(lambda: dict(timeline=[], yes_no=[], picks=[], picked_by=[]))
        for i, e in enumerate(self.events):
            if e["paper_index"] < self.paper_index or not self.mine(e, i):
                continue
            r, a = rounds[e["paper_index"]], e["action"]
            r["timeline"].append(
                dict(
                    event_id=e["event_id"],
                    attempt_id=e.get("attempt_id"),
                    action=a,
                    me=self.about_me(e),
                    text=self.sentence(e, i),
                )
            )
            if a == "shortlisted":
                r["shortlist"] = dict(
                    attempt_id=e.get("attempt_id"),
                    candidate_count=e.get("candidate_count"),
                    options=[
                        dict(label=self.name(k, i), p=v, kept=k in e["kept"])
                        for k, v in sorted(e.get("probabilities", {}).items(), key=lambda x: -x[1])
                    ],
                )
            elif a == "pair_scored":
                mine = self.is_me(e, i, e["source_id"])
                recovery = " (recovery)" if is_group(e["source_id"]) else ""
                r["yes_no"].append(
                    dict(
                        asked=(
                            "this unit about a group" if mine else "another unit about this group"
                        )
                        + recovery,
                        other=self.name(e["target_id"] if mine else e["source_id"], i),
                        score=e["score"],
                        yes=e["score"] > YES,
                        attempt_id=e.get("attempt_id"),
                        event_id=e["event_id"],
                    )
                )
            elif a in ("fan_in_checked", "fan_in_blocked") and self.about_me(e):
                r.setdefault(a, []).append(
                    dict(label=self.name(e["target_id"], i), value=e["score"])
                )
            elif a == "match_recorded":
                own = self.is_me(e, i, e["source_id"])
                (r["picks"] if own else r["picked_by"]).append(self.pick(e, i))
            elif a == "close_call":
                own = self.is_me(e, i, e["source_id"])
                last = (e.get("reask") or e["first"])["probabilities"]
                (r["picks"] if own else r["picked_by"]).append(
                    dict(
                        close_call=self.sentence(e, i),
                        event_id=e["event_id"],
                        held=e["outcome"] == "held",
                        reasked=bool(e.get("reask")),
                        # The final ask decides; pad so a one-option call still has two numbers.
                        top_two=(sorted(last.values(), reverse=True) + [0.0, 0.0])[:2],
                        options=[
                            dict(label=self.name(k, i), p=v)
                            for k, v in sorted(last.items(), key=lambda x: -x[1])
                        ],
                    )
                )
        out = []
        for k in sorted(rounds):
            r = rounds[k]
            r.update(paper_index=k, paper=self.replay.papers[k][1], own=k == self.paper_index)
            # A rescued subsection's paragraph is placed again: judge only what followed.
            cut = max(
                (
                    t["event_id"]
                    for t in r["timeline"]
                    if t["me"] and t["action"] in ("member_removed", "node_removed")
                ),
                default=None,
            )
            view = r
            if cut:
                view = {
                    **r,
                    **{
                        part: [x for x in r[part] if x.get("event_id", "") > cut]
                        for part in ("timeline", "yes_no", "picks", "picked_by")
                    },
                }
            v = self.verdict(view)
            moved = [t for t in r["timeline"] if t["me"] and t["action"] == "subsection_reassigned"]
            if cut:
                v["text"] = "Its subsection moved to another section group. " + v["text"]
            elif moved:
                v = said(" ".join(t["text"] for t in moved), "Jev", v["evidence"])
            r.update(
                verdict=v["text"], decided_by=v["by"], evidence=v["evidence"], quiet=v["quiet"]
            )
            out.append(r)
        return out

    def verdict(self, r):
        """What this round did to the unit, who decided it, and the one piece of evidence.

        `by` is Jev (yes/no scores and rankings), Claude (role statements) or Rule (fixed
        Python rules: fan-in, close-call holds, recovery). Quiet rounds changed nothing for
        the unit itself.
        """
        mine = [t for t in r["timeline"] if t["me"]]
        own = [p for p in r["picks"] if "picked" in p]
        fan_in = [t for t in mine if t["action"].endswith("fan_in_added")]
        if fan_in:
            evidence = (
                check_bars(r, "fan_in_checked")
                or yes_no_bars(r)
                or (ranking_bars(own[:1]) or ranking_bars(r["picked_by"][:1], mine=False))
            )
            return said(fan_in[0]["text"], "Rule", evidence)
        merged = [t["text"] for t in mine if t["action"] == "node_merged"]
        if merged:
            return said("Recovered: " + merged[0], "Rule", ranking_bars(own[-1:]))
        if any(t["action"] == "member_added" for t in mine):
            text = f"Mutual match: it picked {own[0]['picked'] if own else 'a group'}, which picked it back."
            return said(text, "Jev", ranking_bars(own[:1]))
        if any(t["action"] == "node_created" for t in mine):
            if r["paper_index"] == 1:
                return said("First paper: every unit starts its own group.", "Rule", None)
            why = self.why_alone(r, own)
            return said("Started alone. " + why["text"], why["by"], why["evidence"])
        if own and own[-1]["direction"] == "singleton_to_group":
            why = self.why_alone(r, own[-1:])
            return said("Stayed alone in recovery. " + why["text"], why["by"], why["evidence"])
        blocked = [t for t in mine if t["action"] == "fan_in_blocked"]
        if blocked:
            return said(
                "Stayed where it was. " + blocked[-1]["text"],
                "Jev",
                check_bars(r, "fan_in_blocked"),
            )
        joined = [t for t in r["timeline"] if t["action"] in ("member_added", "node_merged")]
        if joined:
            return said(
                f"Its group grew: {len(joined)} unit(s) or groups joined.", "Jev", None, True
            )
        if own:
            text = (
                f"No change. As a group it picked {own[-1]['picked']}, which did not pick it back."
            )
            return said(text, "Jev", ranking_bars(own[-1:], mine=False), True)
        return said("No change to its group.", "Jev", None, True)

    def why_alone(self, r, own):
        blocked = [t for t in r["timeline"] if t["me"] and t["action"] == "fan_in_blocked"]
        if blocked:
            return said(blocked[-1]["text"], "Jev", check_bars(r, "fan_in_blocked"))
        held = [p for p in r["picks"] if p.get("held")]
        if held:
            close, (a, b) = held[0], held[0]["top_two"]
            again = " after a re-ask" if held[0]["reasked"] else ""
            return said(
                f"Its top two options were too close to call ({a:.2f} vs {b:.2f}{again}), "
                "so the pick was dropped.",
                "Rule",
                bars("Its top options were too close to call", close["options"][:5], "p"),
            )
        asked = [y for y in r["yes_no"] if y["asked"].startswith("this unit")]
        if asked and not any(y["yes"] for y in asked):
            best = max(asked, key=lambda y: y["score"])
            text = f"Jev said no to every group (best {best['score']:.2f}: {best['other']})."
            return said(text, "Jev", yes_no_bars(r))
        if not own:
            return said("It made no pick.", "Jev", None)
        pick = own[-1]
        if pick["picked"] == "no match":
            if pick["gate"] is not None:
                text = f"Jev's has-match gate said no ({pick['gate']:.2f} ≤ {YES})."
                gate = [dict(label="Has a match?", value=pick["gate"])]
                return said(text, "Jev", dict(title="Jev's has-match gate", bars=gate, line=YES))
            return said("No group passed the yes/no step.", "Jev", yes_no_bars(r))
        back = [p for p in r["picked_by"] if "picked" in p and p["chooser"] == pick["picked"]]
        reply = f"that group picked {back[0]['picked']}" if back else "that group made no pick"
        text = f"It picked {pick['picked']}, but {reply}, and fan-in did not apply."
        return said(text, "Jev", ranking_bars([pick]))


def check_bars(r, action):
    """Jev's fan-in check scores in this round, as the evidence for a fan-in verdict."""
    title = "Jev's fan-in check: does it fit the group?"
    return bars(title, r.get(action, []), "value", line=YES)


def said(text, by, evidence, quiet=False):
    return dict(text=text, by=by, evidence=evidence, quiet=quiet)


def bars(title, rows, field, line=None, mark=None, n=6):
    rows = [dict(label=x["label"], value=x[field], mark=x["label"] == mark) for x in rows[:n]]
    return dict(title=title, bars=rows, line=line) if rows else None


def ranking_bars(picks, mine=True):
    """The decisive ranking: how the chooser spread its probability over the options."""
    pick = next((p for p in picks if p.get("ranking")), None)
    if not pick:
        return None
    title = f"How {'this unit' if mine else pick['chooser']} ranked its options"
    return bars(title, pick["ranking"], "p", mark=pick["picked"])


def yes_no_bars(r):
    """This unit's own yes/no scores against each group, with Jev's 0.5 line."""
    asked = [
        dict(label=y["other"], score=y["score"])
        for y in r["yes_no"]
        if y["asked"].startswith("this unit")
    ]
    asked.sort(key=lambda y: -y["score"])
    return bars("Jev yes/no: does it belong with each group?", asked, "score", line=YES)


def units(trace):
    """Every unit that entered the graph, for the searchable list."""
    rows = []
    for (pid, uid), info in sorted(
        trace.replay.units.items(), key=lambda x: (x[1]["paper_index"], x[0][1])
    ):
        size = len(trace.replay.members.get(trace.replay.where((pid, uid)), []))
        title = trace.texts.get((pid, uid), {}).get("title", "")
        rows.append(
            dict(
                id=unit_key(pid, uid),
                title=f"{pid}:{uid} {title}".strip(),
                stage=info["level"],
                status="alone" if size == 1 else f"group of {size}",
                paper=info["paper_index"],
            )
        )
    return rows


def across_runs(root, paper_id, unit_id):
    """Where the same unit landed in every run under root that exported a graph."""
    rows = []
    for path in sorted(root.glob("*/revisions/revision-*/dataset/graph.json")):
        graph = read_json(path)
        order = {p: f"P{i}" for i, p in enumerate(graph.get("paper_order", []), 1)}
        for node in graph.get("nodes", []):
            ids = [(m["paper_id"], m["unit_id"]) for m in node["members"]]
            if (paper_id, unit_id) in ids:
                rows.append(
                    dict(
                        run=path.parents[3].name,
                        revision=path.parents[1].name,
                        group=node["node_id"],
                        others=[
                            f"{order.get(p, p)} {p}:{u}"
                            for p, u in ids
                            if (p, u) != (paper_id, unit_id)
                        ],
                    )
                )
    return rows


STATUS = {
    "matched": "matched",
    "fan_in": "fan-in",
    "moved_in": "moved in",
    "recovered": "recovered",
    "alone": "alone",
}


def row(trace, key):
    """One outline row: what the unit is, how it is grouped, and with which papers."""
    replay, (pid, uid) = trace.replay, key
    node = replay.where(key)
    info = trace.texts.get(key, {})
    others = [m for m in replay.members.get(node, []) if m != key]
    snippet = " ".join((info.get("text") or "").split()[:12])
    return dict(
        key=unit_key(pid, uid),
        unit_id=uid,
        level=replay.units[key]["level"],
        title=replay.title(pid, uid) or snippet or uid,
        status=replay.status(key),
        with_papers=sorted({f"P{replay.paper_of(p)}" for p, _ in others}),
        group=dict(id=node, name=replay.name(node)),
        split=[replay.name(g) for g in replay.split.get(key, []) if g != node],
        moved_to=replay.name(replay.rescued[key]) if key in replay.rescued else None,
    )


def outline(trace):
    """Each paper's sections in reading order, with their paragraphs nested inside."""
    replay, papers = trace.replay, []
    for index, (pid, title) in sorted(replay.papers.items()):
        keys = sorted(k for k, v in replay.units.items() if k[0] == pid)
        sections = {k[1]: dict(row(trace, k), paragraphs=[]) for k in keys if ".p" not in k[1]}
        for k in keys:
            if ".p" not in k[1]:
                continue
            parts = k[1].split(".")[:-1]
            # The deepest enclosing (sub)section that entered the graph holds the paragraph.
            home = next(
                (
                    ".".join(parts[:n])
                    for n in range(len(parts), 0, -1)
                    if ".".join(parts[:n]) in sections
                ),
                parts[0],
            )
            if home not in sections:
                sections[home] = dict(key=None, unit_id=home, title=home, paragraphs=[])
            sections[home]["paragraphs"].append(row(trace, k))
        papers.append(
            dict(
                index=index,
                label=f"P{index}",
                paper_id=pid,
                title=title,
                sections=list(sections.values()),
            )
        )
    return dict(papers=papers)


SINGLETONS = (
    " Units left alone are never offered to each other again, only to groups of two or more."
)


def headline(replay, events, key, rounds):
    """One sentence answering: why is this unit grouped the way it is?"""
    status = replay.status(key)
    loud = [r for r in rounds if not r["quiet"]] or rounds
    if status == "alone":
        text = rounds[0]["verdict"]
        if text.startswith("First paper"):
            text = "It started alone in the first paper, and no later unit picked it back."
        text = re.sub(r"^Started alone\. ", "", text)
        retries = sum(r["verdict"].startswith("Stayed alone in recovery") for r in rounds)
        if retries:
            text += f" Recovery tried {retries} more time{'s' * (retries > 1)} with no mutual pick."
        return "Alone. " + text + SINGLETONS
    paper = events[replay.homes[key][-1][0]]["paper_index"]
    joined = next((r for r in rounds if r["paper_index"] == paper), loud[-1])
    if events[replay.homes[key][-1][0]]["action"] == "node_created":
        later = [r["paper"] for r in rounds if r["paper_index"] > paper and r["timeline"]]
        grew = f", first in {later[0]}" if later else ""
        return f"It started this group, and units from later papers joined it{grew}."
    return joined["verdict"]


def story(trace, key):
    _, pid, uid = key.split(":", 2)
    s = Story(trace, pid, uid)
    replay, node = trace.replay, trace.replay.where((pid, uid))
    info = trace.texts.get((pid, uid), {})
    rounds = s.rounds()
    return dict(
        unit=dict(
            paper_id=pid,
            unit_id=uid,
            paper=f"P{replay.paper_of(pid)} {replay.papers[replay.paper_of(pid)][1]}",
            level=s.level,
            title=info.get("title"),
            text=info.get("text"),
            role_statement=info.get("tag"),
        ),
        status=STATUS[replay.status((pid, uid))],
        headline=headline(replay, trace.events, (pid, uid), rounds),
        grouped_with=[row(trace, m) for m in replay.members.get(node, []) if m != (pid, uid)],
        group=dict(
            id=node,
            name=replay.name(node),
            membership_role=replay.roles.get((pid, uid), "core"),
            members=[replay.unit_label(p, u) for p, u in replay.members.get(node, [])],
            role_statement=replay.group_roles.get(node),
            role_history=replay.role_history.get(node, []),
        ),
        other_runs=across_runs(trace.run.parent, pid, uid),
        papers={f"P{k}": title for k, (_, title) in sorted(replay.papers.items())},
        rounds=rounds,
    )
