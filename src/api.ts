/** One API base for catalog requests, including deployed frontends. */
export function apiEndpoint(path: string): string {
  const base = (import.meta.env.VITE_API_URL || "/api/v1").replace(/\/+$/, "");
  return `${base}/${path.replace(/^\/+/, "")}`;
}

export async function accountResponse(response: Response) {
  let result;
  try { result = await response.json(); }
  catch { throw new Error("We couldn't load your account right now. Check your connection and try again."); }
  if (!response.ok) throw new Error(typeof result?.message === "string" ? result.message : "We couldn't load your account right now. Please try again.");
  return result;
}
