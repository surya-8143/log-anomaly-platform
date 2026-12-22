import { Link } from "react-router";

export function NotFound() {
  return (
    <section className="flex flex-col gap-2">
      <h1 className="text-xl font-semibold">No such page</h1>
      <Link to="/" className="text-sm underline underline-offset-4">
        Back to the overview
      </Link>
    </section>
  );
}
