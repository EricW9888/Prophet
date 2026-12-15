import { readableSourceTitle } from "./source-title";
import type { TimelineItem } from "./api";
import { formatWhen } from "@/lib/dates";

export function formatFeedCalendarDate(value: string): string {
  const date = new Date(value);
  return Number.isFinite(date.getTime())
    ? new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeZone: "UTC" }).format(date)
    : "";
}

export function feedDisplayTime(item: TimelineItem): string {
  if (item.display_time_label === "claim reference date") return formatFeedCalendarDate(item.display_time);
  const date = new Date(item.display_time || item.created_at);
  if (!Number.isFinite(date.getTime())) return "";
  return formatWhen(date);
}

/** Timeline items grouped by their first cited document. */
export type FeedStory = {
  key: string;
  title: string | null;
  sourceName: string | null;
  url: string | null;
  subjects: string[];
  /** Items in the order the view ranked them; the first leads the story. */
  items: TimelineItem[];
  /** Other outlets that ran the same headline, merged into this story. */
  alsoReportedBy: string[];
};

/** A headline compared as words, so outlets' punctuation and case agree. */
function headlineKey(title: string | null): string | null {
  const words = (title ?? "").toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  return words.split(" ").length >= 5 ? words : null;
}

/** Group a view's items by their first source document, keeping the view's order:
 * a story sits where its highest-placed item was. Items without a source stay alone. */
export function groupIntoStories(items: TimelineItem[]): FeedStory[] {
  const stories = new Map<string, FeedStory>();
  for (const item of items) {
    const source = item.sources?.[0];
    const key = source?.raw_evidence_id ? `evidence:${source.raw_evidence_id}` : `item:${item.id}`;
    let story = stories.get(key);
    if (!story) {
      story = {
        key,
        title: readableSourceTitle(source?.title?.trim() || null),
        sourceName: source?.publication_host ?? source?.source_name ?? item.source_name ?? null,
        url: source?.url ?? null,
        subjects: [],
        items: [],
        alsoReportedBy: [],
      };
      stories.set(key, story);
    }
    story.items.push(item);
    const subject = item.subject_name?.trim();
    if (subject && !story.subjects.includes(subject)) story.subjects.push(subject);
  }
  // The same headline from several outlets is one story (2026-12-03: one
  // story appeared three times, once per outlet). Short titles are not merged.
  const byHeadline = new Map<string, FeedStory>();
  const merged: FeedStory[] = [];
  for (const story of stories.values()) {
    const headline = headlineKey(story.title);
    const first = headline ? byHeadline.get(headline) : undefined;
    if (!first) {
      if (headline) byHeadline.set(headline, story);
      merged.push(story);
      continue;
    }
    for (const item of story.items) if (!first.items.includes(item)) first.items.push(item);
    for (const subject of story.subjects) if (!first.subjects.includes(subject)) first.subjects.push(subject);
    const outlet = story.sourceName ?? "another outlet";
    if (outlet !== first.sourceName && !first.alsoReportedBy.includes(outlet)) first.alsoReportedBy.push(outlet);
  }
  return merged;
}
