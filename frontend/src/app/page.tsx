import AppNav from "@/components/AppNav";
import PortfolioHistoryPanel from "@/components/PortfolioHistoryPanel";
import DashboardOverview from "@/components/DashboardOverview";
import PageHeader from "@/components/PageHeader";
import PositionsTable from "@/components/PositionsTable";

export default function Home() {
  return (
    <div className="min-h-screen min-w-0 bg-background text-foreground font-sans">
      <AppNav active="portfolio" />

      <main className="workspace-frame space-y-6 py-6">
        <PageHeader
          title="Portfolio"
          description="Your account, how it has moved, and what you hold. Items that need a decision are counted here and handled in Review."
        />
        <DashboardOverview history={<PortfolioHistoryPanel />}>
          <PositionsTable view="overview" />
        </DashboardOverview>
      </main>
    </div>
  );
}
