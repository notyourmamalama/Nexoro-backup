import Image from "next/image";
import Link from "next/link";

const POINTS = [
  ["Ask once", "One message starts the work."],
  ["See the work", "Follow each task and its result."],
  ["You approve", "Emails wait for your yes."],
];
const LINK =
  "inline-flex min-h-11 items-center rounded-md px-2 underline-offset-4 hover:underline focus-visible:outline-2 focus-visible:outline-[#1f63b4]";

/** Always light, like the sign-in page. The links open the two areas, which send a signed-out visitor to sign-in. */
export default function Home() {
  return (
    <div className="flex min-h-dvh flex-1 flex-col bg-linear-to-b from-[#cfe5fa] via-[#eef6fd] to-white font-sans text-[#17304f] scheme-light">
      <header className="mx-auto flex w-full max-w-5xl items-center justify-between px-5 py-4">
        <p className="flex items-center gap-2.5 text-lg font-semibold">
          <Image src="/nexoro-mark.png" alt="" width={36} height={36} priority />
          Nexoro
        </p>
        <Link href="/app" className={LINK}>
          Sign in
        </Link>
      </header>

      <main className="mx-auto flex w-full max-w-5xl flex-1 flex-col justify-center gap-14 px-5 py-12 sm:gap-20">
        <div className="mx-auto flex max-w-2xl flex-col items-center gap-5 text-center">
          <h1 className="text-4xl leading-tight font-semibold tracking-tight text-balance sm:text-5xl sm:leading-tight">
            Your AI team for everyday office work
          </h1>
          <p className="max-w-xl text-lg text-pretty text-[#3b5072]">
            Give a task in plain words. Your Lead Agent plans it, hands it to the right agents and
            shows you the result.
          </p>
          <Link
            href="/app"
            className="mt-2 inline-flex min-h-12 w-full items-center justify-center rounded-xl bg-[#1f63b4] px-7 font-medium text-white transition-colors hover:bg-[#184f92] focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-[#1f63b4] sm:w-auto"
          >
            Sign in to your workspace
          </Link>
        </div>

        <ul className="grid gap-3 sm:grid-cols-3 sm:gap-4">
          {POINTS.map(([title, text]) => (
            <li key={title} className="rounded-2xl border border-[#c9ddf2] bg-white/80 px-5 py-4">
              <h2 className="font-semibold">{title}</h2>
              <p className="mt-1 text-[#3b5072]">{text}</p>
            </li>
          ))}
        </ul>
      </main>

      <footer className="mx-auto flex w-full max-w-5xl items-center justify-between px-5 py-4 text-sm text-[#3b5072]">
        <p>© Nexoro</p>
        <Link href="/studio" className={LINK}>
          Staff sign-in
        </Link>
      </footer>
    </div>
  );
}
