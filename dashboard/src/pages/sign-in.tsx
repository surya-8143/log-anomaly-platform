import { useMutation } from "@tanstack/react-query";
import { useEffect, type FormEvent } from "react";
import { ApiError, answer } from "@/api/client";
import { useApi } from "@/api/context";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { documentTitle } from "@/navigation";

/** "Try the demo" (a viewer, no password, ADR 0049), or the admin's username and password. */
export function SignIn() {
  const { api, session } = useApi();
  const demo = useMutation({
    mutationFn: () => answer(api.POST("/api/auth/demo")),
    onSuccess: (signedIn) => session.signedIn(signedIn),
  });
  const login = useMutation({
    mutationFn: (body: { username: string; password: string }) =>
      answer(api.POST("/api/auth/login", { body })),
    onSuccess: (signedIn) => session.signedIn(signedIn),
  });
  const error = demo.error ?? login.error;

  useEffect(() => {
    document.title = documentTitle(["Sign in"]);
  }, []);

  function signInAsAdmin(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    login.mutate({
      username: String(form.get("username") ?? ""),
      password: String(form.get("password") ?? ""),
    });
  }

  return (
    <main className="flex min-h-svh items-center justify-center p-4">
      <Card className="w-full max-w-sm">
        <CardHeader>
          <CardTitle>
            <h1>Log anomaly platform</h1>
          </CardTitle>
          <CardDescription>
            A demo shop&apos;s logs, the anomalies a model finds in them, and the incidents they add
            up to.
          </CardDescription>
        </CardHeader>
        <CardContent className="flex flex-col gap-6">
          <Button onClick={() => demo.mutate()} disabled={demo.isPending}>
            Try the demo
          </Button>
          <form onSubmit={signInAsAdmin} className="flex flex-col gap-3">
            <div className="grid gap-2">
              <Label htmlFor="username">Username</Label>
              <Input id="username" name="username" autoComplete="username" required />
            </div>
            <div className="grid gap-2">
              <Label htmlFor="password">Password</Label>
              <Input
                id="password"
                name="password"
                type="password"
                autoComplete="current-password"
                required
              />
            </div>
            <Button type="submit" variant="outline" disabled={login.isPending}>
              Sign in as admin
            </Button>
          </form>
          {error !== null && (
            <p role="alert" className="text-sm text-destructive">
              {error instanceof ApiError ? error.message : "The API cannot be reached."}
            </p>
          )}
        </CardContent>
      </Card>
    </main>
  );
}
