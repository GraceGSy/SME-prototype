import { expect, test, type Page } from "@playwright/test";

// A full run: two papers, two section groups, and one paragraph group inside each.
const papers = ["alpha", "beta"].map((paper) => ({
  paper_id: paper,
  title: paper.toUpperCase(),
  sections: ["Intro", "Method"].map((title, i) => ({
    id: `s${i + 1}`,
    title,
    text: `${paper} ${title} text`,
    tag: title,
    unit_type: "section",
    parent_id: null,
    ordinal: i + 1,
  })),
  paragraphs: ["Intro", "Method"].map((title, i) => ({
    id: `p${i + 1}`,
    title: "",
    text: `${paper} ${title} paragraph`,
    tag: `${title} paragraph`,
    section_id: `s${i + 1}`,
    family_id: `p${i + 1}`,
    ordinal: i + 1,
  })),
}));
const group = (id: string, parent: string | null, unit: string, section: string, kind: string) => ({
  group_id: id,
  role_statement: `Role of ${id}.`,
  parent_group_id: parent,
  members: ["alpha", "beta"].map((paper) => ({
    paper,
    unit_id: unit,
    section_id: section,
    tag: id,
    unit_type: kind,
    ordinal: Number(section.slice(1)),
  })),
});
const snapshot = {
  schema_version: 2,
  mode: "final_snapshot",
  section_groups: [
    group("sg-intro", null, "s1", "s1", "section"),
    group("sg-method", null, "s2", "s2", "section"),
  ],
  groups: [
    group("pg-intro", "sg-intro", "p1", "s1", "paragraph"),
    group("pg-method", "sg-method", "p2", "s2", "paragraph"),
  ],
  singletons: [],
  stats: { section_nodes: 2, paragraph_nodes: 2 },
};
const files: Record<string, unknown> = {
  "dataset.json": {
    schema_version: 1,
    mode: "final_snapshot",
    dataset_id: "full",
    label: "Full run",
    paper_count: 2,
    paragraph_count: 4,
    snapshot_file: "final_snapshot.json",
    stats: snapshot.stats,
  },
  "manifest.json": papers.map((p) => ({
    paper_id: p.paper_id,
    title: p.title,
    file: `${p.paper_id}.json`,
  })),
  "alpha.json": papers[0],
  "beta.json": papers[1],
  "final_snapshot.json": snapshot,
};

async function openFullRun(page: Page, query = "", data = files) {
  await page.route("**/single/public/local.json", (route) =>
    route.fulfill({ json: [{ id: "full", label: "Full run", revisions: ["revision-0001"] }] }),
  );
  await page.route("**/runs/full/revision-0001/*", (route) =>
    route.fulfill({ json: data[new URL(route.request().url()).pathname.split("/").pop()!] }),
  );
  await page.goto("/single/public/?run=full" + query);
  await expect(page.locator("#tutorialLoading")).toHaveText("Ready");
  await page.getByRole("button", { name: "Use Tool", exact: true }).click();
}

const pressed = (page: Page, name: string) =>
  expect(page.getByRole("button", { name, exact: true })).toHaveAttribute("aria-pressed", "true");

test("a full run switches between section and paragraph matching", async ({ page }) => {
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await openFullRun(page);
  await pressed(page, "Paragraphs");
  await pressed(page, "Passage Groups");

  await page.getByRole("button", { name: "Sections", exact: true }).click();
  await pressed(page, "Graphical Explorer");
  await expect(page.getByRole("button", { name: "Passage Groups", exact: true })).toHaveCount(0);
  await expect(page.locator(".gx-node")).toHaveCount(2);
  await expect(page.locator("#legend")).toContainText("Section matching");
  expect(new URL(page.url()).searchParams.get("level")).toBe("sections");

  await page.getByRole("button", { name: "Paper Map", exact: true }).click();
  await expect(page.locator(".paper-map-section-head")).toHaveCount(4);

  // The level survives a reload, so a link can open on sections.
  await page.reload();
  await page.getByRole("button", { name: "Use Tool", exact: true }).click();
  await pressed(page, "Sections");

  await page.getByRole("button", { name: "Paragraphs", exact: true }).click();
  await pressed(page, "Passage Groups");
  await expect(page.locator(".group-card")).toHaveCount(2);
  expect(new URL(page.url()).searchParams.has("level")).toBe(false);
  expect(errors).toEqual([]);
});

test("a run with one section group has no level control", async ({ page }) => {
  await page.goto("/single/public/");
  await expect(page.locator("#tutorialLoading")).toHaveText("Ready");
  await expect(page.locator("#levelControl")).toBeHidden();
});

test("a section whose subsection moved is drawn in both groups' colors", async ({ page }) => {
  // Alpha's Intro keeps its group; its subsection paragraph p3 went to the Method group.
  const alpha = structuredClone(papers[0]);
  alpha.paragraphs.push({ ...alpha.paragraphs[0], id: "p3", text: "alpha moved paragraph" });
  const rescued = structuredClone(snapshot) as typeof snapshot & Record<string, unknown>;
  const [intro, method] = rescued.section_groups;
  Object.assign(intro.members[0], { spans_group_ids: ["sg-intro", "sg-method"] });
  Object.assign(method, {
    subsections: [
      {
        paper: "alpha",
        section_id: "s1",
        subsection_id: "s1.ss0001",
        from_group_id: "sg-intro",
        paragraph_ids: ["p3"],
      },
    ],
  });
  const moved = group("pg-moved", "sg-method", "p3", "s1", "paragraph");
  moved.members = [moved.members[0]];
  Object.assign(rescued, { singletons: [moved] });
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await openFullRun(page, "", {
    ...files,
    "alpha.json": alpha,
    "final_snapshot.json": rescued,
    "dataset.json": { ...(files["dataset.json"] as object), paragraph_count: 5 },
  });
  await page.getByRole("button", { name: "Sections", exact: true }).click();
  await page.getByRole("button", { name: "Paper Map", exact: true }).click();
  // The whole box is split into one band per group, side by side: here 50/50.
  const split = page.locator('.paper-map-column[data-paper="alpha"] article.split');
  await expect(split).toHaveCount(1);
  await expect(split).toHaveAttribute("title", /spans 2 section groups/);
  const bands = await split.evaluate((el) => getComputedStyle(el).backgroundImage);
  expect(bands).toContain("linear-gradient(to right");
  expect(bands).toContain("50%");
  await expect(page.locator(".paper-map-split")).toHaveCount(0);
  await expect(page.locator('.paper-map-column[data-paper="beta"] article.split')).toHaveCount(0);

  await page.getByRole("button", { name: "Paragraphs", exact: true }).click();
  await page.getByRole("button", { name: "Paper Map", exact: true }).click();
  await expect(page.locator(".paper-map-moved")).toHaveText(
    "Subsection moved to: Role of sg-method.",
  );
  expect(errors).toEqual([]);
});
