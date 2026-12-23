import { answer, type Api } from "@/api/client";
import { PAGE, everyTemplate, type Catalog } from "./templates-data";

/** Every template, with its lines in [since, until): the API's 24 hours if not given. */
export function readCatalog(
  api: Api,
  span: { since?: string; until?: string } = {},
): Promise<Catalog> {
  return everyTemplate((cursor) =>
    answer(
      api.GET("/api/templates", {
        params: { query: { ...span, limit: PAGE, ...(cursor === null ? {} : { cursor }) } },
      }),
    ),
  );
}
