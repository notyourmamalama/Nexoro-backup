import { Jost } from "next/font/google";

import { Opening } from "@/components/opening/opening";

import "./login.css";

const jost = Jost({ variable: "--font-jost", subsets: ["latin"], weight: "400" });

/** One sky for every sign-in page: the opening plays into it and moving between these pages leaves it running. */
export default function SignInLayout({ children }: LayoutProps<"/login">) {
  return (
    <div className={jost.variable}>
      <Opening>{children}</Opening>
    </div>
  );
}
