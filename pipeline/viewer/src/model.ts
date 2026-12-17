import type { Group, Paper, Paragraph, Snapshot } from "./contracts";

export interface GroupEntry {
  group: Group;
  singleton: boolean;
  color: string;
  fill: string;
}
export interface Model {
  papers: Paper[];
  sections: Group[];
  shared: GroupEntry[];
  singletons: GroupEntry[];
  groups: Map<string, GroupEntry>;
  paragraphs: Map<string, Paragraph>;
  membership: Map<string, GroupEntry>;
}
const HUES = [205, 25, 145, 48, 275, 175, 350, 95, 230, 8, 160, 62];
export const PAPER_COLORS = ["#4c6ef5", "#f76707", "#37b24d", "#e64980", "#ae3ec9", "#f59f00"];
export const unitKey = (paper: string, unit: string): string => `${paper}:${unit}`;

// Papers a group holds: its members' papers plus those of subsections rescued into it.
// A section group that took in another paper's subsection is shared, even with one section.
export function groupPapers(group: Group): Set<string> {
  const papers = new Set(group.members.map((member) => member.paper));
  for (const sub of ("subsections" in group && group.subsections) || []) papers.add(sub.paper);
  return papers;
}

// Canonical graph nodes partition paragraphs; ambiguous or incomplete exports are errors.
export function buildModel(papers: Paper[], snapshot: Snapshot): Model {
  const paragraphs = new Map<string, Paragraph>();
  const paperIds = new Set<string>();
  for (const paper of papers) {
    if (paperIds.has(paper.paper_id)) throw new Error("Duplicate paper ID");
    paperIds.add(paper.paper_id);
    const sectionIds = new Set(paper.sections.map((section) => section.id));
    if (sectionIds.size !== paper.sections.length) throw new Error("Duplicate section ID");
    for (const paragraph of paper.paragraphs) {
      const key = unitKey(paper.paper_id, paragraph.id);
      if (!sectionIds.has(paragraph.section_id)) throw new Error("Unknown paragraph section");
      if (paragraphs.has(key)) throw new Error("Duplicate paragraph ID");
      paragraphs.set(key, paragraph);
    }
  }
  return {
    papers,
    sections: snapshot.section_groups,
    paragraphs,
    ...indexGroups(paragraphs, snapshot.groups, snapshot.singletons),
  };
}

export function buildSectionMap(papers: Paper[], sectionGroups: Group[]) {
  const sections = new Set(papers.flatMap((p) => p.sections.map((s) => unitKey(p.paper_id, s.id))));
  if (
    new Set(papers.map((p) => p.paper_id)).size !== papers.length ||
    sections.size !== papers.reduce((total, p) => total + p.sections.length, 0)
  )
    throw new Error("Duplicate paper or section ID");
  // Shared means more than one paper: fan-in can put two sections of one paper together,
  // and a rescued subsection brings its own paper.
  const papersIn = (group: Group) => groupPapers(group).size;
  return {
    papers,
    ...indexGroups(
      sections,
      sectionGroups.filter((group) => papersIn(group) > 1),
      sectionGroups.filter((group) => papersIn(group) === 1),
    ),
  };
}

export interface Splits {
  // Section key -> its own group, then each group one of its subsections went to.
  sections: Map<string, GroupEntry[]>;
  // Paragraph key -> the section group its rescued subsection went to, for subsections
  // with a paragraph that matched there: these take that group's tint in the section's
  // text, as the bands do.
  tints: Map<string, GroupEntry>;
}

// Subsection rescue: a section stays in its own group while a subsection's paragraphs
// sit in another; the section is drawn in every group's color. Every rescued subsection
// counts, whether or not its paragraphs then matched there.
export function buildSplits(sectionMap: Pick<Model, "groups" | "membership">): Splits {
  const splits: Splits = { sections: new Map(), tints: new Map() };
  for (const entry of sectionMap.groups.values()) {
    // The export lists, per section, the groups its content really matched in.
    for (const member of entry.group.members) {
      const spans = "spans_group_ids" in member ? member.spans_group_ids : undefined;
      if (!spans || spans.length < 2) continue;
      const groups = spans.map((id) => sectionMap.groups.get(id));
      if (groups.some((group) => !group)) throw new Error("Unknown section span group");
      splits.sections.set(unitKey(member.paper, member.unit_id), groups as GroupEntry[]);
    }
  }
  for (const entry of sectionMap.groups.values()) {
    for (const sub of ("subsections" in entry.group && entry.group.subsections) || []) {
      for (const id of sub.paragraph_ids) splits.tints.set(unitKey(sub.paper, id), entry);
      // The export lists a group in spans only when a moved paragraph matched there;
      // add the others so the section shows a band for every group it went to.
      const key = unitKey(sub.paper, sub.section_id);
      const home = sectionMap.membership.get(key);
      const bands = splits.sections.get(key) ?? (home ? [home] : []);
      if (!bands.includes(entry)) bands.push(entry);
      if (bands.length > 1) splits.sections.set(key, bands);
    }
  }
  return splits;
}

// A light tint of a group's color: text over it stays readable.
export function bandTint(entry: GroupEntry, tint = 22): string {
  return `color-mix(in srgb, ${entry.color} ${tint}%, white)`;
}

// Equal hard-edged bands, one per group, with a hairline between neighbours. Bands are
// a light tint of each group's color, so the text over them stays readable.
export function splitBands(entries: GroupEntry[], direction = "to right", tint = 22): string {
  const step = 100 / entries.length;
  const stops = entries.flatMap((entry, i) => {
    const color = tint < 100 ? `color-mix(in srgb, ${entry.color} ${tint}%, white)` : entry.color;
    const start = i ? `calc(${i * step}% + 0.5px)` : "0%";
    const end = i < entries.length - 1 ? `calc(${(i + 1) * step}% - 0.5px)` : "100%";
    const line =
      i < entries.length - 1 ? [`rgb(0 0 0 / 0.18) ${end} calc(${(i + 1) * step}% + 0.5px)`] : [];
    return [`${color} ${start} ${end}`, ...line];
  });
  return `linear-gradient(${direction}, ${stops.join(", ")})`;
}

// The pattern board for a section checkpoint: every section group is a structural
// block, matched or not. No paragraph groups exist before paragraph matching runs.
export function buildSectionBoardModel(papers: Paper[], sectionGroups: Group[]): Model {
  buildSectionMap(papers, sectionGroups); // Same partition checks as the paper map.
  return {
    papers,
    sections: sectionGroups,
    shared: [],
    singletons: [],
    groups: new Map(),
    paragraphs: new Map(),
    membership: new Map(),
  };
}

function indexGroups(
  units: { has(key: string): boolean; size: number },
  sharedGroups: Group[],
  singletonGroups: Group[],
) {
  const groups = new Map<string, GroupEntry>();
  const membership = new Map<string, GroupEntry>();
  const entries = (items: Group[], singleton: boolean): GroupEntry[] =>
    items.map((group, index) => {
      if (groups.has(group.group_id)) throw new Error("Duplicate group ID");
      const hue = HUES[index % HUES.length] + Math.floor(index / HUES.length) * 11;
      const entry = {
        group,
        singleton,
        color: singleton ? "#868e96" : `hsl(${hue % 360} 58% 38%)`,
        fill: singleton ? "#f8f9fa" : `hsl(${hue % 360} 72% 95%)`,
      };
      const represented = groupPapers(group);
      if (singleton ? represented.size !== 1 : represented.size < 2)
        throw new Error("Incorrect shared/singleton classification");
      groups.set(group.group_id, entry);
      for (const member of group.members) {
        const key = unitKey(member.paper, member.unit_id);
        if (!units.has(key)) throw new Error("Unknown group member");
        if (membership.has(key)) throw new Error("Source unit appears in multiple groups");
        membership.set(key, entry);
      }
      return entry;
    });
  const shared = entries(sharedGroups, false);
  const singletons = entries(singletonGroups, true);
  if (membership.size !== units.size)
    throw new Error("Snapshot does not account for every source unit");
  return { shared, singletons, groups, membership };
}
