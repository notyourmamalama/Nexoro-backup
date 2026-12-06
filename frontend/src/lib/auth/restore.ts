/**
 * The browser may keep a left page whole and show it again on Back or Forward, even after a sign-out or another
 * account's sign-in. Such a page is hidden when put away and loaded afresh when brought back.
 */
export function guardRestore(win: Window): () => void {
  const hide = (event: PageTransitionEvent) => {
    if (event.persisted) win.document.documentElement.style.visibility = "hidden";
  };
  const reload = (event: PageTransitionEvent) => {
    if (event.persisted) win.location.reload();
  };
  win.addEventListener("pagehide", hide);
  win.addEventListener("pageshow", reload);
  return () => {
    win.removeEventListener("pagehide", hide);
    win.removeEventListener("pageshow", reload);
  };
}
