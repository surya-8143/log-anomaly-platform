/** A page task 7.2 builds. */
export function Placeholder({ title }: { title: string }) {
  return (
    <section className="flex flex-col gap-2">
      <h1 className="text-xl font-semibold">{title}</h1>
      <p className="text-sm text-muted-foreground">This page comes in task 7.2.</p>
    </section>
  );
}
