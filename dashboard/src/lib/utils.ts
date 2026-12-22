import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

/** Tailwind classes joined, a later class winning over an earlier one it contradicts. */
export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}
