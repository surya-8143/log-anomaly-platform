import { createContext, use, useSyncExternalStore } from "react";
import type { Api } from "./client";
import type { Me, Session } from "./session";

export interface ApiValue {
  api: Api;
  session: Session;
}

/** The API's client and the session, for every component under <App>. */
export const ApiContext = createContext<ApiValue | null>(null);

export function useApi(): ApiValue {
  const value = use(ApiContext);
  if (value === null) throw new Error("useApi needs <ApiContext> above it");
  return value;
}

/** Who is signed in, or null; the component draws again when that changes. */
export function useUser(): Me | null {
  const { session } = useApi();
  return useSyncExternalStore(session.subscribe, session.user);
}
