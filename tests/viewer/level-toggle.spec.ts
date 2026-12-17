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
  // The whole box is split into one band per group, stacked: own group on top.
  const split = page.locator('.paper-map-column[data-paper="alpha"] article.split');
  await expect(split).toHaveCount(1);
  await expect(split).toHaveAttribute("title", /spans 2 section groups/);
  const bands = split.locator(".paper-map-band");
  await expect(bands).toHaveCount(2);
  expect(await bands.evaluateAll((els) => els.map((el) => el.dataset.band))).toEqual([
    "sg-intro",
    "sg-method",
  ]);
  const [top, bottom] = await bands.evaluateAll((els) =>
    els.map((el) => el.getBoundingClientRect().top),
  );
  expect(bottom).toBeGreaterThan(top);
  await expect(page.locator(".paper-map-split")).toHaveCount(0);
  await expect(page.locator('.paper-map-column[data-paper="beta"] article.split')).toHaveCount(0);

  // Clicking the lower band selects its group, as clicking a Method section would.
  const box = (await split.boundingBox())!;
  // In the box's padding, so the click lands on the band, not on its text.
  await page.mouse.click(box.x + 3, box.y + box.height * 0.75);
  await expect(page.locator('.paper-map-legend-item[data-group="sg-method"]')).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await expect(split).toHaveClass(/selected/);
  await expect(
    page.locator('.paper-map-column[data-paper="beta"] article.highlight'),
  ).toHaveAttribute("data-group", "sg-method");
  await expect(bands.nth(1)).toHaveClass(/active/);
  await expect(bands.nth(0)).toHaveClass(/muted/);
  // The upper band selects the section's own group.
  await page.mouse.click(box.x + 3, box.y + box.height * 0.25);
  await expect(page.locator('.paper-map-legend-item[data-group="sg-intro"]')).toHaveAttribute(
    "aria-pressed",
    "true",
  );

  // Its text: the moved subsection's paragraph takes the Method group's tint.
  await split.locator("summary").click();
  const tints = await split
    .locator(".paper-map-section-paragraph")
    .evaluateAll((els) => els.map((el) => el.dataset.band));
  expect(tints).toEqual(["sg-intro", "sg-method"]);
  // Clicking a tinted paragraph selects the group of its colour.
  await split.locator('.paper-map-section-paragraph[data-band="sg-method"]').click();
  await expect(page.locator('.paper-map-legend-item[data-group="sg-method"]')).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  await expect(bands.nth(1)).toHaveClass(/active/);
  await expect(
    page.locator('.paper-map-column[data-paper="beta"] article.highlight'),
  ).toHaveAttribute("data-group", "sg-method");
  await split.locator('.paper-map-section-paragraph[data-band="sg-intro"]').click();
  await expect(page.locator('.paper-map-legend-item[data-group="sg-intro"]')).toHaveAttribute(
    "aria-pressed",
    "true",
  );

  await page.getByRole("button", { name: "Paragraphs", exact: true }).click();
  await page.getByRole("button", { name: "Paper Map", exact: true }).click();
  // No "Subsection moved to" line at paragraph level any more.
  await expect(page.locator(".paper-map-paragraph").first()).toBeVisible();
  await expect(page.getByText("Subsection moved to")).toHaveCount(0);
  expect(errors).toEqual([]);
});

test("a lone section that took in another paper's subsection is a shared group", async ({
  page,
}) => {
  // Alpha's Intro is alone; beta's Method subsection (p3) was rescued into its group,
  // and none of p3 matched there. It is still a group, with a color and a band.
  const beta = structuredClone(papers[1]);
  beta.paragraphs.push({ ...beta.paragraphs[1], id: "p3", text: "beta rescued paragraph" });
  const rescued = structuredClone(snapshot) as typeof snapshot & Record<string, unknown>;
  const solo = group("sg-solo", null, "s1", "s1", "section");
  solo.members = [solo.members[0]];
  Object.assign(solo, {
    subsections: [
      {
        paper: "beta",
        section_id: "s2",
        subsection_id: "s2.ss0001",
        from_group_id: "sg-rest",
        paragraph_ids: ["p3"],
        matched_paragraph_ids: [],
      },
    ],
  });
  const rest = group("sg-rest", null, "s2", "s2", "section");
  rest.members.push({ ...solo.members[0], paper: "beta", unit_id: "s1", section_id: "s1" });
  const moved = group("pg-moved", "sg-solo", "p3", "s2", "paragraph");
  moved.members = [{ ...moved.members[1] }];
  Object.assign(rescued, { section_groups: [solo, rest], singletons: [moved] });
  const errors: string[] = [];
  page.on("pageerror", (error) => errors.push(error.message));
  await openFullRun(page, "", {
    ...files,
    "beta.json": beta,
    "final_snapshot.json": rescued,
    "dataset.json": { ...(files["dataset.json"] as object), paragraph_count: 5 },
  });
  await page.getByRole("button", { name: "Sections", exact: true }).click();
  await page.getByRole("button", { name: "Paper Map", exact: true }).click();
  const alphaIntro = page.locator(
    '.paper-map-column[data-paper="alpha"] article[data-group="sg-solo"]',
  );
  await expect(alphaIntro).toHaveCount(1);
  await expect(alphaIntro).not.toHaveClass(/singleton/);
  const split = page.locator('.paper-map-column[data-paper="beta"] article.split');
  await expect(split).toHaveCount(1);
  expect(
    await split.locator(".paper-map-band").evaluateAll((els) => els.map((el) => el.dataset.band)),
  ).toEqual(["sg-rest", "sg-solo"]);
  await page.getByRole("button", { name: "Graphical Explorer", exact: true }).click();
  await expect(page.locator(".gx-node", { hasText: "Role of sg-solo." })).toContainText("2/2");
  expect(errors).toEqual([]);
});
