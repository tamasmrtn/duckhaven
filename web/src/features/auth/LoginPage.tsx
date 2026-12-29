import { useEffect, useState } from "react";
import logoLight from "@/assets/logo-light.svg";
import logoDark from "@/assets/logo-dark.svg";
import { useNavigate, useSearch } from "@tanstack/react-router";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useAuthMethods, useLogin } from "@/queries/auth";
import { useSetupStatus } from "@/queries/setup";
import { useQueryClient } from "@tanstack/react-query";
import { workspacesApi } from "@/api/workspaces";
import { ApiError } from "@/api/client";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { keepReturnTo, safeReturnTo, takeReturnTo } from "./returnTo";

export function LoginPage() {
  useDocumentTitle("Sign in");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState(() =>
    new URLSearchParams(window.location.search).get("error") === "sso"
      ? "Single sign-on failed. Try again or sign in locally."
      : "",
  );
  const login = useLogin();
  const navigate = useNavigate();
  const returnTo = safeReturnTo(useSearch({ from: "/login" }).redirect);
  const qc = useQueryClient();
  const setupStatus = useSetupStatus();
  const methods = useAuthMethods();

  // Brand-new install lands here from the index route; bounce to /setup so the
  // operator creates the first admin before any login attempt.
  useEffect(() => {
    if (setupStatus.data?.needs_admin) {
      void navigate({ to: "/setup" });
    }
  }, [setupStatus.data, navigate]);

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    try {
      await login.mutateAsync({ email, password });
      // A path kept before a failed single sign-on is used when the link
      // carries none, and is dropped either way.
      const kept = takeReturnTo();
      const back = returnTo ?? kept;
      if (back) {
        void navigate({ href: back });
        return;
      }
      const workspaces = await qc.fetchQuery({
        queryKey: ["workspaces"],
        queryFn: workspacesApi.list,
      });
      const first = workspaces[0];
      void navigate(
        first
          ? { to: "/$ws/worksheets", params: { ws: first.slug } }
          : { to: "/welcome" },
      );
    } catch (err) {
      // A refused attempt says when to retry; every other failure looks the same.
      setError(
        err instanceof ApiError && err.code === "too_many_sign_in_attempts"
          ? err.message
          : "Invalid credentials.",
      );
    }
  }

  return (
    <div className="flex min-h-screen items-center justify-center bg-[var(--bg-canvas)]">
      <div className="w-full max-w-sm space-y-6 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-8 shadow-e2">
        {/* Logo */}
        <div className="flex flex-col items-center gap-2">
          <img
            src={logoLight}
            alt="DuckHaven"
            className="w-40 h-auto block dark:hidden"
          />
          <img
            src={logoDark}
            alt="DuckHaven"
            className="w-40 h-auto hidden dark:block"
          />
          <p className="text-center text-balance text-sm text-text-secondary">
            SQL workspace over Apache Iceberg and DuckLake
          </p>
        </div>

        <form onSubmit={handleSubmit} className="space-y-4">
          <div className="space-y-2">
            <Label htmlFor="email" className="text-sm">
              Email
            </Label>
            <Input
              id="email"
              type="email"
              autoComplete="email"
              placeholder="you@duckhaven.local"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
              className="h-9"
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="password" className="text-sm">
              Password
            </Label>
            <Input
              id="password"
              type="password"
              autoComplete="current-password"
              placeholder="Enter your password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
              className="h-9"
            />
          </div>

          {error && (
            <p
              className="text-xs text-[var(--status-failed)]"
              role="alert"
              aria-live="polite"
            >
              {error}
            </p>
          )}

          <Button
            type="submit"
            className="w-full h-9"
            disabled={login.isPending}
          >
            {login.isPending ? "Signing in…" : "Sign in"}
          </Button>
        </form>

        {(methods.data?.oidc_providers?.length ?? 0) > 0 && (
          <>
            <div className="flex items-center gap-3">
              <div className="h-px flex-1 bg-[var(--border-subtle)]" />
              <span className="text-2xs text-text-tertiary">or</span>
              <div className="h-px flex-1 bg-[var(--border-subtle)]" />
            </div>
            <div className="space-y-2">
              {methods.data?.oidc_providers.map((p) => (
                <Button
                  key={p.id}
                  type="button"
                  variant="outline"
                  className="w-full h-9"
                  onClick={() => {
                    if (returnTo) keepReturnTo(returnTo);
                    window.location.href = `/api/auth/oidc/${p.id}/login`;
                  }}
                >
                  Sign in with {p.label}
                </Button>
              ))}
            </div>
          </>
        )}
      </div>
    </div>
  );
}
