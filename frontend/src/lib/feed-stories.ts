import { readableSourceTitle } from "./source-title";
import type { TimelineItem } from "./api";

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
  return date.toLocaleString();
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
};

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
        sourceName: source?.source_name ?? item.source_name ?? null,
        url: source?.url ?? null,
        subjects: [],
        items: [],
      };
      stories.set(key, story);
    }
    story.items.push(item);
    const subject = item.subject_name?.trim();
    if (subject && !story.subjects.includes(subject)) story.subjects.push(subject);
  }
  return [...stories.values()];
}
