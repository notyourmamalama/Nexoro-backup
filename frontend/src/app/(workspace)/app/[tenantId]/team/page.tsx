import { Workforce } from "@/components/workforce";

export default function TeamPage() {
  return (
    <main className="arrive mx-auto flex w-full max-w-6xl flex-1 flex-col gap-12 px-4 py-8 sm:px-8">
      <header className="mx-auto flex max-w-xl flex-col gap-1 text-center">
        <h1 className="text-2xl font-semibold tracking-tight">AI Workforce</h1>
        <p className="text-sm text-(--muted)">
          The Lead Agent receives your requests and hands parts of them to specialists. Select an
          agent to see what it does, what it is working on and what it has produced.
        </p>
      </header>
      <section aria-label="AI workforce">
        <Workforce />
      </section>
    </main>
  );
}
