import { groupLabel, type Paper } from "./contracts";
import { element, escapeHtml as html } from "./dom";
import {
  type GroupEntry,
  type Model,
  type Splits,
  bandTint,
  groupPapers,
  splitBands,
  unitKey,
} from "./model";

export class PaperMapView {
  private selected: string | null = null;
  private hideUnselected = false;
  private showSingletons = false;
  private syncScroll = false;
  private syncing = false;
  private scroll = new Map<string, number>();

  constructor(
    private host: HTMLElement,
    private model: Pick<Model, "papers" | "groups" | "shared" | "singletons" | "membership">,
    private sectionsOnly = false,
    private splits?: Splits,
  ) {}

  // A section whose subsection went to another section group spans several groups.
  private spans(paper: string, section: string): string {
    const entries = this.splits?.sections.get(unitKey(paper, section));
    if (!entries) return "";
    const names = entries.map((entry) => groupLabel(entry.group)).join("; ");
    return `Its content spans ${entries.length} section groups: ${names}`;
  }

  // A section's paragraphs, each tinted with the group it belongs to: the section's own,
  // or the group its subsection moved to when that move shows as a band.
  private sectionText(paper: Paper, section: { id: string; text: string }, own: GroupEntry) {
    const paragraphs = paper.paragraphs.filter((p) => p.section_id === section.id);
    if (!paragraphs.length)
      return `<div class="paper-map-paragraph-text">${html(section.text)}</div>`;
    const bands = this.splits?.sections.get(unitKey(paper.paper_id, section.id)) ?? [own];
    return paragraphs
      .map((p) => {
        const moved = this.splits?.tints.get(unitKey(paper.paper_id, p.id));
        const group = moved && bands.includes(moved) ? moved : own;
        return `<p class="paper-map-paragraph-text paper-map-section-paragraph" data-band="${html(group.group.group_id)}" style="--band:${bandTint(group)}">${html(p.text)}</p>`;
      })
      .join("");
  }

  // One clickable band per group, behind the box's text; the band picks the group.
  private bands(entries: GroupEntry[]): string {
    return `<div class="paper-map-bands" aria-hidden="true">${entries
      .map(
        (entry) =>
          `<span class="paper-map-band" data-band="${html(entry.group.group_id)}" style="--band:${bandTint(entry)}"></span>`,
      )
      .join("")}</div>`;
  }

  // The groups a box belongs to: a split section's bands, else its one group.
  private static groupsOf(item: HTMLElement): string[] {
    return item.dataset.groups?.split(" ") ?? [item.dataset.group!];
  }

  // The group of the band under the pointer (the box's own group from the keyboard).
  private bandAt(item: HTMLElement, event: MouseEvent): string {
    const groups = PaperMapView.groupsOf(item);
    if (groups.length < 2 || !event.clientY) return groups[0];
    const bounds = item.getBoundingClientRect();
    const share = (event.clientY - bounds.top) / bounds.height;
    return groups[Math.min(groups.length - 1, Math.max(0, Math.floor(share * groups.length)))];
  }

  // Paragraph level: a thin marker beside the section heading, in each group's color.
  private stripe(paper: string, section: string): string {
    const entries = this.splits?.sections.get(unitKey(paper, section));
    if (!entries) return "";
    return `<span class="paper-map-split" style="background:${splitBands(entries, "to bottom", 100)}"
      title="${html(this.spans(paper, section))}"></span>`;
  }

  render(): void {
    this.host.innerHTML = `<div class="paper-map-shell"><div class="paper-map-overview">
      <div class="paper-map-control-row">
        <span class="paper-map-summary">${this.model.shared.length} ${this.sectionsOnly ? "matched section groups" : "shared groups"}; ${this.model.singletons.length} ${this.sectionsOnly ? "unmatched sections" : "singleton passages"}</span>
        <label class="paper-map-sync-toggle"><input id="paperMapSyncScroll" type="checkbox"${this.syncScroll ? " checked" : ""}> Sync paper scrolling</label>
        <label class="paper-map-hide-unselected-toggle"><input id="paperMapHideUnselected" type="checkbox"> Hide unselected</label>
        <button class="paper-map-action-button" id="paperMapSingletonToggle" type="button" aria-pressed="${this.showSingletons}">${this.showSingletons ? "Hide" : "Show"} ${this.sectionsOnly ? "unmatched sections" : "singleton passages"}</button>
        <button class="paper-map-action-button" id="paperMapClear" type="button">Clear selection</button>
      </div>
      <div class="paper-map-legend paper-map-shared-legend" aria-label="Shared groups">${this.legend(this.model.shared)}</div>
      <div class="paper-map-singleton-tray"${this.showSingletons ? "" : " hidden"}>
        <div class="paper-map-singleton-label">${this.sectionsOnly ? "Unmatched sections" : "Singleton passages"}</div>
        <div class="paper-map-legend paper-map-singleton-legend">${this.legend(this.model.singletons)}</div>
      </div>
      </div><div class="paper-map-columns" style="--paper-count:${this.model.papers.length}">
      ${this.model.papers
        .map(
          (paper) => `<section class="paper-map-column" data-paper="${html(paper.paper_id)}">
        <div class="paper-map-paper-head">${html(paper.title)}</div>
        <div class="paper-map-column-indicator paper-map-column-indicator-top"></div>
        ${paper.sections
          .map(
            (
              section,
            ) => `${this.sectionsOnly ? "" : `<h2 class="paper-map-section-head">${this.stripe(paper.paper_id, section.id)}${html(section.title)}</h2>`}
          ${(this.sectionsOnly
            ? [section]
            : paper.paragraphs.filter((unit) => unit.section_id === section.id)
          )
            .map((unit) => {
              const entry = this.model.membership.get(unitKey(paper.paper_id, unit.id))!;
              // Section level: a split section's whole box shows each group's band.
              const bands = this.sectionsOnly
                ? this.splits?.sections.get(unitKey(paper.paper_id, unit.id))
                : undefined;
              return `<article class="paper-map-paragraph${entry.singleton ? " singleton" : ""}${bands ? " split" : ""}" tabindex="0" role="button"
              aria-label="${html(this.sectionsOnly ? unit.title : unit.tag)}" data-group="${html(entry.group.group_id)}"
              ${bands ? `data-groups="${html(bands.map((band) => band.group.group_id).join(" "))}" title="${html(this.spans(paper.paper_id, unit.id))}"` : ""}
              style="--group-color:${entry.color};--group-fill:${entry.fill}">
              ${bands ? this.bands(bands) : ""}
              ${this.sectionsOnly ? `<h2 class="paper-map-section-head">${html(unit.title)}</h2>` : `<div class="paper-map-paragraph-meta">${html(unit.id)}</div>`}
              <div class="paper-map-paragraph-question">${html(unit.tag)}</div>
              ${this.sectionsOnly ? `<details><summary>Read section text</summary>${this.sectionText(paper, unit, entry)}</details>` : `<div class="paper-map-paragraph-text">${html(unit.text)}</div>`}
            </article>`;
            })
            .join("")}`,
          )
          .join("")}
        <div class="paper-map-column-indicator paper-map-column-indicator-bottom"></div></section>`,
        )
        .join("")}
      </div></div>`;
    element<HTMLInputElement>("#paperMapSyncScroll", this.host).addEventListener(
      "change",
      (event) => {
        this.syncScroll = (event.currentTarget as HTMLInputElement).checked;
      },
    );
    element<HTMLInputElement>("#paperMapHideUnselected", this.host).addEventListener(
      "change",
      (event) => {
        this.hideUnselected = (event.currentTarget as HTMLInputElement).checked;
        this.emphasize();
      },
    );
    element("#paperMapSingletonToggle", this.host).addEventListener("click", () => {
      this.showSingletons = !this.showSingletons;
      if (!this.showSingletons && this.selected && this.model.groups.get(this.selected)?.singleton)
        this.selected = null;
      this.render();
    });
    element("#paperMapClear", this.host).addEventListener("click", () => this.select(null));
    this.host.querySelectorAll<HTMLElement>("[data-group]").forEach((item) => {
      const id = item.dataset.group!;
      item.addEventListener("click", (event) => {
        const target = event.target as Element;
        // A tinted paragraph of an expanded section selects the group of its colour,
        // unless the click finished selecting some of its text.
        const tinted = target.closest<HTMLElement>(".paper-map-section-paragraph");
        if (tinted) {
          if (getSelection()?.isCollapsed !== false) this.select(tinted.dataset.band!);
          return;
        }
        if (target.closest("details")) return;
        if (item.dataset.groups) return this.select(this.bandAt(item, event));
        this.select(
          item.classList.contains("paper-map-legend-item") && this.selected === id ? null : id,
        );
      });
      if (item.dataset.groups)
        item.addEventListener("mousemove", (event) => {
          const band = this.bandAt(item, event);
          if (item.dataset.hover === band) return;
          item.dataset.hover = band;
          item.title = groupLabel(this.model.groups.get(band)!.group);
          this.emphasize(band);
        });
      if (item.tagName !== "BUTTON")
        item.addEventListener("keydown", (event) => {
          if (event.target === item && (event.key === "Enter" || event.key === " ")) {
            event.preventDefault();
            item.click();
          }
        });
      item.addEventListener("mouseenter", () => {
        this.emphasize(id);
        if (item.classList.contains("paper-map-legend-item")) this.tooltip(item, id);
      });
      item.addEventListener("mouseleave", () => {
        delete item.dataset.hover;
        this.emphasize();
        this.hideTooltip();
      });
      item.addEventListener("focus", () => {
        if (item.classList.contains("paper-map-legend-item")) this.tooltip(item, id);
      });
      item.addEventListener("blur", () => this.hideTooltip());
    });
    const columns = [...this.host.querySelectorAll<HTMLElement>(".paper-map-column")];
    for (const column of columns) {
      column.scrollTop = this.scroll.get(column.dataset.paper!) ?? 0;
      column.addEventListener(
        "scroll",
        () => {
          this.scroll.set(column.dataset.paper!, column.scrollTop);
          this.hideTooltip();
          if (this.syncScroll && !this.syncing) {
            this.syncing = true;
            const fraction =
              column.scrollTop / Math.max(1, column.scrollHeight - column.clientHeight);
            for (const other of columns)
              if (other !== column) {
                other.scrollTop = fraction * (other.scrollHeight - other.clientHeight);
              }
            requestAnimationFrame(() => {
              this.syncing = false;
            });
          }
          this.indicators();
        },
        { passive: true },
      );
    }
    this.emphasize();
    this.resize();
    this.revealQuestion();
  }

  private legend(entries: GroupEntry[]): string {
    return [...entries]
      .sort((a, b) => b.group.members.length - a.group.members.length)
      .map(
        (entry) =>
          `<button type="button" class="paper-map-legend-item${entry.singleton ? " singleton" : ""}" data-group="${html(entry.group.group_id)}"
        style="--group-color:${entry.color};--group-fill:${entry.fill}">
        <span class="paper-map-swatch"></span><span class="paper-map-legend-question">${html(groupLabel(entry.group))}</span>
        <span class="paper-map-legend-count">${entry.group.members.length}</span></button>`,
      )
      .join("");
  }

  private select(id: string | null): void {
    this.selected = id;
    if (id) {
      // Role navigation aligns independent locations, never proportional scroll positions.
      this.syncScroll = false;
      element<HTMLInputElement>("#paperMapSyncScroll", this.host).checked = false;
    }
    if (id && this.model.groups.get(id)?.singleton && !this.showSingletons) {
      this.showSingletons = true;
      this.render();
    }
    this.emphasize();
    if (id) {
      for (const column of this.host.querySelectorAll<HTMLElement>(".paper-map-column")) {
        const target = [...column.querySelectorAll<HTMLElement>(".paper-map-paragraph")].find(
          (item) => PaperMapView.groupsOf(item).includes(id),
        );
        if (target)
          column.scrollTop +=
            target.getBoundingClientRect().top -
            column.getBoundingClientRect().top -
            element(".paper-map-paper-head", column).offsetHeight -
            10;
      }
    }
    this.revealQuestion();
    this.hideTooltip();
    this.indicators();
  }

  private revealQuestion(): void {
    const question = [...this.host.querySelectorAll<HTMLElement>(".paper-map-legend-item")].find(
      (item) => item.dataset.group === this.selected,
    );
    if (!question) return;
    const legend = question.parentElement!;
    legend.scrollTop +=
      question.getBoundingClientRect().top -
      legend.getBoundingClientRect().top -
      (legend.clientHeight - question.offsetHeight) / 2;
  }

  private emphasize(hover: string | null = null): void {
    if (!this.selected) this.hideUnselected = false;
    const active = this.selected ?? hover;
    const toggle = element<HTMLInputElement>("#paperMapHideUnselected", this.host);
    toggle.disabled = this.selected === null;
    toggle.checked = this.hideUnselected;
    this.host.querySelectorAll<HTMLElement>("[data-group]").forEach((item) => {
      const groups = PaperMapView.groupsOf(item);
      const matches = !!active && groups.includes(active);
      const selected = !!this.selected && groups.includes(this.selected);
      item.classList.toggle("highlight", matches);
      item.classList.toggle("dim", !!active && !matches);
      item.classList.toggle("selected", selected);
      item.setAttribute("aria-pressed", String(selected));
      // A split section stands out in the band of the active group; its other bands fade.
      for (const band of item.querySelectorAll<HTMLElement>(".paper-map-band")) {
        band.classList.toggle("active", matches && band.dataset.band === active);
        band.classList.toggle("muted", matches && band.dataset.band !== active);
      }
      item.classList.toggle(
        "hidden",
        item.classList.contains("paper-map-paragraph") && this.hideUnselected && !matches,
      );
    });
    const entry = this.selected ? this.model.groups.get(this.selected) : undefined;
    const papers = entry ? groupPapers(entry.group) : new Set<string>();
    for (const column of this.host.querySelectorAll<HTMLElement>(".paper-map-column")) {
      const matches = papers.has(column.dataset.paper!);
      column.classList.toggle("has-selection", matches);
      if (matches) column.style.setProperty("--group-color", entry!.color);
      else column.style.removeProperty("--group-color");
    }
    this.indicators();
  }

  private indicators(): void {
    for (const column of this.host.querySelectorAll<HTMLElement>(".paper-map-column")) {
      const bounds = column.getBoundingClientRect();
      const items = [...column.querySelectorAll<HTMLElement>(".paper-map-paragraph")].filter(
        (item) => !!this.selected && PaperMapView.groupsOf(item).includes(this.selected),
      );
      const above = items.filter(
        (item) => item.getBoundingClientRect().bottom < bounds.top + 60,
      ).length;
      const below = items.filter((item) => item.getBoundingClientRect().top > bounds.bottom).length;
      for (const [side, count] of [
        ["top", above],
        ["bottom", below],
      ] as const) {
        const indicator = element(`.paper-map-column-indicator-${side}`, column);
        indicator.classList.toggle("visible", count > 0);
        indicator.textContent = `${count} selected ${this.sectionsOnly ? "sections" : "paragraphs"} ${side === "top" ? "above" : "below"}`;
      }
    }
  }

  private subsectionNote(entry: GroupEntry): string {
    const count = ("subsections" in entry.group && entry.group.subsections?.length) || 0;
    return count ? ` + ${count} rescued subsection${count === 1 ? "" : "s"}` : "";
  }

  private tooltip(anchor: HTMLElement, id: string): void {
    const entry = this.model.groups.get(id)!;
    const tip = element("#paperMapQuestionPreview");
    element("#paperMapQuestionPreviewText").textContent = groupLabel(entry.group);
    element("#paperMapQuestionPreviewMeta").textContent =
      `${entry.group.members.length} ${this.sectionsOnly ? "sections" : "paragraphs"}${this.subsectionNote(entry)}; ${groupPapers(entry.group).size} papers`;
    tip.style.setProperty("--group-color", entry.color);
    tip.classList.add("visible");
    tip.setAttribute("aria-hidden", "false");
    const bounds = anchor.getBoundingClientRect();
    tip.style.left = Math.max(12, Math.min(bounds.left, innerWidth - tip.offsetWidth - 12)) + "px";
    tip.style.top =
      Math.max(12, Math.min(bounds.bottom + 8, innerHeight - tip.offsetHeight - 12)) + "px";
  }

  hideTooltip(): void {
    element("#paperMapQuestionPreview").classList.remove("visible");
    element("#paperMapQuestionPreview").setAttribute("aria-hidden", "true");
  }

  resize(): void {
    this.hideTooltip();
    const shell = this.host.querySelector<HTMLElement>(".paper-map-shell");
    if (shell)
      shell.style.height =
        Math.max(520, innerHeight - shell.getBoundingClientRect().top - 16) + "px";
    this.indicators();
  }
}
