/** One message on a page of its own, always light like the front page. */
export const NOTICE_ACTION =
  "inline-flex min-h-11 cursor-pointer items-center rounded-xl bg-[#1f63b4] px-6 font-medium text-white transition-colors hover:bg-[#184f92] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#1f63b4]";
export const NOTICE_LINK =
  "inline-flex min-h-11 cursor-pointer items-center rounded-md px-2 underline underline-offset-4 focus-visible:outline-2 focus-visible:outline-[#1f63b4]";

export function NoticePage({
  title,
  text,
  children,
}: {
  title: string;
  text: string;
  children?: React.ReactNode;
}) {
  return (
    <main className="flex min-h-dvh flex-1 flex-col items-center justify-center gap-4 bg-linear-to-b from-[#cfe5fa] via-[#eef6fd] to-white px-5 py-12 text-center font-sans text-[#17304f] scheme-light">
      <h1 className="text-3xl font-semibold tracking-tight text-balance">{title}</h1>
      <p role="status" className="max-w-md text-pretty text-[#3b5072]">
        {text}
      </p>
      <div className="mt-2 flex flex-wrap items-center justify-center gap-3">{children}</div>
    </main>
  );
}
