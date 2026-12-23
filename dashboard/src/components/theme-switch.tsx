import { Monitor, Moon, Sun, type LucideIcon } from "lucide-react";
import { cn } from "@/lib/utils";
import { setTheme, useTheme, type Theme } from "@/theme";

const OPTIONS: readonly { theme: Theme; label: string; icon: LucideIcon }[] = [
  { theme: "light", label: "Light", icon: Sun },
  { theme: "dark", label: "Dark", icon: Moon },
  { theme: "system", label: "System", icon: Monitor },
];

/**
 * Light, dark, or the system's (ADR 0069): three radio buttons drawn as one control, so the
 * keyboard moves through them with the arrow keys, as with any radio group.
 */
export function ThemeSwitch() {
  const theme = useTheme();
  return (
    <fieldset className="flex rounded-md border bg-background p-0.5">
      <legend className="sr-only">Theme</legend>
      {OPTIONS.map(({ theme: option, label, icon: Icon }) => (
        <label
          key={option}
          className={cn(
            "flex flex-1 cursor-pointer items-center justify-center gap-1 rounded-sm py-1 text-xs has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring",
            theme === option
              ? "bg-accent font-medium text-accent-foreground"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          <input
            type="radio"
            name="theme"
            value={option}
            checked={theme === option}
            onChange={() => setTheme(option)}
            className="sr-only"
          />
          <Icon className="size-3.5" aria-hidden />
          {label}
        </label>
      ))}
    </fieldset>
  );
}
