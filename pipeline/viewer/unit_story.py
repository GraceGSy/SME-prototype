"""Explain one unit's matching history from a run's journals, without calling a model.

A unit's story has one round per paper insertion. In its own paper the unit is the new
unit: it gets a shortlist, Jev yes/no scores and its own ranked pick, and existing
groups pick among the new units. In later papers its group is an existing group that
new units score, that picks among them, and that fan-in or recovery can merge. Every
row names the journal event or attempt it came from.
"""

from collections import defaultdict

from ..files import read_json

YES = 0.5  # Jev's has_match gate: a score at or below this is a no (jev_selection.choose).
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

    def __init__(self, events):
        self.papers = {}  # paper_index -> (paper_id, title)
        self.units = {}  # (paper_id, unit_id) -> {"level", "paper_index"}
        self.roles = {}  # (paper_id, unit_id) -> latest membership role
        self.members = {}  # node -> [(paper_id, unit_id)]; merged nodes keep their last list
        self.group_roles = {}  # node -> latest group role statement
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
            elif e["action"] == "role_statement_generated":
                self.group_roles[e["node_id"]] = e["role_statement"]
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

    def unit_label(self, paper_id, unit_id):
        index = next((k for k, (p, _) in self.papers.items() if p == paper_id), "?")
        return f"P{index} {unit_id}"

    def label(self, node, shown=3):
        """`#a601 (10): P1 s0002.p0002, P4 s0002.p0002, P2 s0002.p0001, ...`"""
        members = self.members.get(node, [])
        names = [self.unit_label(*m) for m in members[:shown]]
        more = ", ..." if len(members) > shown else ""
        return f"#{node.rsplit('-', 1)[-1][:4]} ({len(members)}): " + ", ".join(names) + more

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
        members = [e.get("member") or {}, *e.get("members", [])]
        if any((m.get("paper_id"), m.get("unit_id")) == self.key for m in members):
            return True
        return e["action"].endswith("fan_in_added") and (e["paper_id"], e["unit_id"]) == self.key

    def mine(self, e, i):
        if e.get("level", self.level) != self.level:
            return False
        if self.about_me(e):
            return True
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
            way = e["direction"].replace("_", " ")
            return f"Pick ({way}): {n(e['source_id'])} picked {n(e.get('target_id'))}"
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
            who = self.replay.unit_label(e["paper_id"], e["unit_id"])
            if e.get("direction") == "group_to_new":
                return (
                    f"Reverse fan-in: {who}'s group picked new unit {n(e.get('selected_unit_id'))}, "
                    f"which joined {n(e['node_id'])}. {who} sits next to that group's member "
                    f"{e['reciprocal_unit_id']}, so it moved in. Its own yes/no was not checked."
                )
            return (
                f"Fan-in: {who} picked {n(e['node_id'])} one-way. It sits next to "
                f"{e['reciprocal_unit_id']}, a mutual member there, so it joined as fan-in."
            )
        if a == "projected_edge_ignored":
            return (
                f"{n(e['source_group_id'])} picked {e['selected_unit_id']}, but that unit "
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
                    )
                )
            elif a == "match_recorded":
                own = self.is_me(e, i, e["source_id"])
                (r["picks"] if own else r["picked_by"]).append(self.pick(e, i))
            elif a == "close_call":
                own = self.is_me(e, i, e["source_id"])
                (r["picks"] if own else r["picked_by"]).append(
                    dict(close_call=self.sentence(e, i), event_id=e["event_id"])
                )
        out = []
        for k in sorted(rounds):
            r = rounds[k]
            r.update(paper_index=k, paper=self.replay.papers[k][1], own=k == self.paper_index)
            r["verdict"] = self.verdict(r)
            out.append(r)
        return out

    def verdict(self, r):
        """One plain sentence on what this round did to the unit's grouping."""
        mine = [t for t in r["timeline"] if t["me"]]
        moves = [t["text"] for t in mine if "fan_in" in t["action"]]
        if moves:
            return moves[0]
        merged = [t["text"] for t in mine if t["action"] == "node_merged"]
        if merged:
            return "Recovered: " + merged[0]
        if any(t["action"] == "member_added" for t in mine):
            own = [p for p in r["picks"] if "picked" in p]
            return f"Mutual match: it picked {own[0]['picked'] if own else 'a group'}, which picked it back."
        own = [p for p in r["picks"] if "picked" in p]
        if any(t["action"] == "node_created" for t in mine):
            if r["paper_index"] == 1:
                return "First paper: every unit starts its own group."
            return "Started alone. " + self.why_alone(r, own)
        if own and own[-1]["direction"] == "singleton_to_group":
            return "Stayed alone in recovery. " + self.why_alone(r, own[-1:])
        joined = [t for t in r["timeline"] if t["action"] in ("member_added", "node_merged")]
        if joined:
            return f"Its group changed: {len(joined)} unit(s) or groups joined."
        if own:
            return (
                f"No change. As a group it picked {own[-1]['picked']}, which did not pick it back."
            )
        return "No change to its group."

    def why_alone(self, r, own):
        held = [
            p["close_call"] for p in r["picks"] if "close_call" in p and " held" in p["close_call"]
        ]
        if held:
            return held[0] + ". A held close call drops the pick."
        asked = [y for y in r["yes_no"] if y["asked"].startswith("this unit")]
        if asked and not any(y["yes"] for y in asked):
            best = max(asked, key=lambda y: y["score"])
            return f"Jev said no to every group (best {best['score']:.2f}: {best['other']})."
        if not own:
            return "It made no pick."
        pick = own[-1]
        if pick["picked"] == "no match":
            if pick["gate"] is not None:
                return f"Jev's has-match gate said no ({pick['gate']:.2f} ≤ {YES})."
            return "No group passed the yes/no step."
        back = [p for p in r["picked_by"] if "picked" in p and p["chooser"] == pick["picked"]]
        reply = f"that group picked {back[0]['picked']}" if back else "that group made no pick"
        return f"It picked {pick['picked']}, but {reply}, and fan-in did not apply."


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


def story(trace, key):
    _, pid, uid = key.split(":", 2)
    s = Story(trace, pid, uid)
    replay, node = trace.replay, trace.replay.where((pid, uid))
    info = trace.texts.get((pid, uid), {})
    return dict(
        unit=dict(
            paper_id=pid,
            unit_id=uid,
            level=s.level,
            title=info.get("title"),
            text=info.get("text"),
            role_statement=info.get("tag"),
        ),
        group=dict(
            id=node,
            membership_role=replay.roles.get((pid, uid), "core"),
            members=[replay.unit_label(p, u) for p, u in replay.members.get(node, [])],
            role_statement=replay.group_roles.get(node),
        ),
        other_runs=across_runs(trace.run.parent, pid, uid),
        papers={f"P{k}": title for k, (_, title) in sorted(replay.papers.items())},
        rounds=s.rounds(),
    )
