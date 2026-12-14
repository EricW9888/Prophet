"use client";

import AppNav from "@/components/AppNav";
import OutcomeScoreboard from "@/components/OutcomeScoreboard";
import PageHeader from "@/components/PageHeader";
import TradeJournal from "@/components/TradeJournal";

export default function DecisionsPage() {
  return (
    <div className="min-h-screen bg-background text-foreground font-sans">
      <AppNav active="portfolio" />
      <main className="workspace-frame space-y-10 py-8">
        <PageHeader
          eyebrow="Portfolio"
          title="Decisions"
          description="Your trades and Prophet's calls, and how each turned out."
        />
        <TradeJournal />
        <OutcomeScoreboard />
      </main>
    </div>
  );
}
