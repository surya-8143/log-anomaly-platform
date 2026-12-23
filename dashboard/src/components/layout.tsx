import { useMutation } from "@tanstack/react-query";
import { LogOut, Menu, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { NavLink, Outlet, ScrollRestoration, useLocation, useMatches } from "react-router";
import { useApi, useUser } from "@/api/context";
import { ThemeSwitch } from "@/components/theme-switch";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { APP, PAGES, documentTitle, titleIn } from "@/navigation";

/**
 * The pages' frame (ADR 0069): the sidebar with the pages, who is signed in, the theme and
 * signing out, and the page the address names.
 *
 * - From 768 px wide the sidebar stays at the left, and stays in view as the page scrolls.
 *   Narrower, it folds into a bar at the top with a menu button.
 * - "Skip to content" is the first thing the keyboard reaches.
 * - Opening another page moves the focus to it, so a screen reader starts there, and sets
 *   the tab's title. The scroll goes back to the top, or to where it was on Back.
 */
export function Layout() {
  const { api, session } = useApi();
  const user = useUser();
  const signOut = useMutation({
    mutationFn: () => api.POST("/api/auth/logout"),
    // Signed out on the page whatever the API answered: at worst its cookie expires unused.
    onSettled: () => session.signedOut(),
  });
  const [menuOpen, setMenuOpen] = useState(false);
  const menuButton = useRef<HTMLButtonElement>(null);
  const main = useRef<HTMLElement>(null);
  const { pathname } = useLocation();
  const title = documentTitle(useMatches().map((match) => titleIn(match.handle)));

  useEffect(() => {
    document.title = title;
  }, [title]);

  // Another page, not the first: the focus moves to it (a change of its filters does not).
  const shown = useRef(pathname);
  useEffect(() => {
    if (shown.current === pathname) return;
    shown.current = pathname;
    main.current?.focus({ preventScroll: true });
  }, [pathname]);

  useEffect(() => {
    if (!menuOpen) return;
    const close = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setMenuOpen(false);
      menuButton.current?.focus();
    };
    document.addEventListener("keydown", close);
    return () => document.removeEventListener("keydown", close);
  }, [menuOpen]);

  return (
    <div className="flex min-h-svh flex-col md:flex-row">
      <a
        href="#main"
        className="fixed top-2 left-2 z-50 -translate-y-[200%] rounded-md bg-background px-3 py-2 text-sm font-medium shadow-md ring-2 ring-ring transition-transform focus:translate-y-0"
      >
        Skip to content
      </a>
      <header className="flex items-center justify-between border-b bg-muted/40 px-4 py-2 md:hidden">
        <p className="text-sm font-semibold">{APP}</p>
        <Button
          ref={menuButton}
          variant="ghost"
          size="icon-sm"
          aria-expanded={menuOpen}
          aria-controls="menu"
          aria-label={menuOpen ? "Close the menu" : "Open the menu"}
          onClick={() => setMenuOpen((open) => !open)}
        >
          {menuOpen ? <X aria-hidden /> : <Menu aria-hidden />}
        </Button>
      </header>
      <aside
        id="menu"
        className={cn(
          "flex-col border-b bg-muted/40 md:sticky md:top-0 md:flex md:h-svh md:w-56 md:shrink-0 md:border-r md:border-b-0",
          menuOpen ? "flex" : "hidden",
        )}
      >
        <p className="hidden px-4 py-5 text-sm font-semibold md:block">{APP}</p>
        <nav
          aria-label="Pages"
          className="flex flex-col gap-1 p-2 md:flex-1 md:overflow-y-auto md:py-0"
        >
          {PAGES.map(({ path, title: name, icon: Icon }) => (
            <NavLink
              key={path}
              to={path}
              end={path === "/"}
              onClick={() => setMenuOpen(false)}
              className={({ isActive }) =>
                cn(
                  "flex items-center gap-2 rounded-md px-3 py-2 text-sm text-muted-foreground hover:bg-accent hover:text-accent-foreground",
                  isActive && "bg-accent font-medium text-accent-foreground",
                )
              }
            >
              <Icon className="size-4" aria-hidden />
              {name}
            </NavLink>
          ))}
        </nav>
        <div className="flex flex-col gap-2 border-t p-3 text-sm">
          <div>
            <p className="truncate font-medium">{user?.username}</p>
            <p className="text-xs text-muted-foreground">
              {user?.role === "admin" ? "Admin" : "Viewer"}
            </p>
          </div>
          <ThemeSwitch />
          <Button
            variant="outline"
            size="sm"
            className="w-full"
            disabled={signOut.isPending}
            onClick={() => signOut.mutate()}
          >
            <LogOut aria-hidden />
            Sign out
          </Button>
        </div>
      </aside>
      <main id="main" ref={main} tabIndex={-1} className="min-w-0 flex-1 p-4 outline-none md:p-6">
        <Outlet />
      </main>
      <ScrollRestoration />
    </div>
  );
}
