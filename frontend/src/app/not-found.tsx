import Link from "next/link";
import AppNav from "@/components/AppNav";
import PageHeader from "@/components/PageHeader";
import { NAV_SECTIONS, SETTINGS_HREF } from "@/lib/navigation";

/** An address with no page: say so, and offer every page the menu offers. */
export default function NotFound() {
  return (
    <div className="min-h-screen bg-background text-foreground font-sans">
      <AppNav />
      <main className="workspace-frame space-y-8 py-8">
        <PageHeader
          title="Page not found"
          description="Nothing is at this address. It may be mistyped, or the page may have moved. These are Prophet's pages."
        />
        <nav aria-label="Prophet's pages" className="grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
          {NAV_SECTIONS.map(section => (
            <section key={section.key}>
              <h2 className="text-sm font-semibold">{section.label}</h2>
              <ul className="mt-2 space-y-1 text-sm">
                {section.pages.map(page => (
                  <li key={page.href}><Link href={page.href} className="text-action underline">{page.label}</Link></li>
                ))}
              </ul>
            </section>
          ))}
          <section>
            <h2 className="text-sm font-semibold">Settings</h2>
            <ul className="mt-2 text-sm"><li><Link href={SETTINGS_HREF} className="text-action underline">Settings</Link></li></ul>
          </section>
        </nav>
      </main>
    </div>
  );
}
