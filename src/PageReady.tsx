import type { ReactNode } from "react";

/** Content is already behind the real auth/catalog/Suspense loading states; do not add a second "ready" status screen. */
export function PageReady({ children }: { children: ReactNode; detail?: string }) {
  return <>{children}</>;
}
