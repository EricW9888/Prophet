import { type RefObject, useEffect } from "react";

/** Close a header menu (a `<details>`) on an outside press or Escape, returning focus to its summary. */
export function useDismissableDisclosure(disclosure: RefObject<HTMLDetailsElement | null>) {
  useEffect(() => {
    const dismiss = (event: PointerEvent) => { if (!disclosure.current?.contains(event.target as Node)) disclosure.current?.removeAttribute("open"); };
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape" && disclosure.current?.open) { disclosure.current.removeAttribute("open"); disclosure.current.querySelector("summary")?.focus(); } };
    document.addEventListener("pointerdown", dismiss);
    document.addEventListener("keydown", escape);
    return () => { document.removeEventListener("pointerdown", dismiss); document.removeEventListener("keydown", escape); };
  }, [disclosure]);
}
