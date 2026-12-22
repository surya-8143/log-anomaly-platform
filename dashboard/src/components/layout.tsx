import { useMutation } from "@tanstack/react-query";
import { LogOut } from "lucide-react";
import { NavLink, Outlet } from "react-router";
import { useApi, useUser } from "@/api/context";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { PAGES } from "@/navigation";

/** The sidebar with the pages and who is signed in, and the page the address names. */
export function Layout() {
  const { api, session } = useApi();
  const user = useUser();
  const signOut = useMutation({
    mutationFn: () => api.POST("/api/auth/logout"),
    // Signed out on the page whatever the API answered: at worst its cookie expires unused.
    onSettled: () => session.signedOut(),
  });

  return (
    <div className="flex min-h-svh">
      <aside className="flex w-56 shrink-0 flex-col border-r bg-muted/40">
        <p className="px-4 py-5 text-sm font-semibold">Log anomaly platform</p>
        <nav aria-label="Pages" className="flex flex-1 flex-col gap-1 px-2">
          {PAGES.map(({ path, title, icon: Icon }) => (
            <NavLink
              key={path}
              to={path}
              end={path === "/"}
              className={({ isActive }) =>
                cn(
                  "flex items-center gap-2 rounded-md px-3 py-2 text-sm text-muted-foreground hover:bg-accent hover:text-accent-foreground",
                  isActive && "bg-accent font-medium text-accent-foreground",
                )
              }
            >
              <Icon className="size-4" aria-hidden />
              {title}
            </NavLink>
          ))}
        </nav>
        <div className="border-t p-3 text-sm">
          <p className="truncate font-medium">{user?.username}</p>
          <p className="text-xs text-muted-foreground">
            {user?.role === "admin" ? "Admin" : "Viewer"}
          </p>
          <Button
            variant="outline"
            size="sm"
            className="mt-2 w-full"
            disabled={signOut.isPending}
            onClick={() => signOut.mutate()}
          >
            <LogOut aria-hidden />
            Sign out
          </Button>
        </div>
      </aside>
      <main className="min-w-0 flex-1 p-6">
        <Outlet />
      </main>
    </div>
  );
}
