import { NextResponse, type NextRequest } from "next/server";

export function middleware(req: NextRequest) {
  if (req.cookies.get("session")?.value) return NextResponse.next();
  // With `skipMiddlewareUrlNormalize` (next.config) req.url has the same origin as the
  // router's internal URL, so Next rewrites this Location to a relative "/login" —
  // the internal host never leaks to the browser behind a reverse proxy.
  return NextResponse.redirect(new URL("/login", req.url));
}

export const config = {
  // Everything except /login, /api/*, Next internals and static files.
  matcher: ["/((?!login|api/|api$|_next/|favicon\\.ico|robots\\.txt).*)"],
};
