import {
  CopilotRuntime,
  ExperimentalEmptyAdapter,
  copilotRuntimeNextJSAppRouterEndpoint,
} from "@copilotkit/runtime";
import { HttpAgent } from "@ag-ui/client";
import { NextRequest } from "next/server";

const middlewareUrl =
  process.env.AG_UI_MIDDLEWARE_URL ?? "http://127.0.0.1:8080/agent";
const iapExpectedAudience = process.env.IAP_JWT_AUDIENCE ?? "";
const upstreamUserTokenHeader =
  process.env.AG_UI_UPSTREAM_USER_TOKEN_HEADER ?? "";

interface CachedToken {
  token: string;
  expiresAtMs: number;
}

let cachedIdToken: CachedToken | null = null;

function decodeJwtPayload(jwt: string): Record<string, unknown> | null {
  const parts = jwt.split(".");
  if (parts.length !== 3 || !parts[1]) {
    return null;
  }
  try {
    const base64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = base64.padEnd(Math.ceil(base64.length / 4) * 4, "=");
    const json = Buffer.from(padded, "base64").toString("utf-8");
    const parsed = JSON.parse(json);
    return parsed && typeof parsed === "object"
      ? (parsed as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
}

/**
 * Extract the authenticated end-user identity injected by Cloud Run native IAP.
 *
 * Security boundary: This helper validates `iss`, `exp`, and optional
 * `IAP_JWT_AUDIENCE`, but does NOT cryptographically verify the ES256 signature
 * against Google's IAP JWKS. That is safe ONLY when the frontend Cloud Run
 * service is deployed with `--iap --no-allow-unauthenticated` and ONLY the IAP
 * service agent holds `roles/run.invoker`, guaranteeing that IAP strips and
 * overwrites `X-Goog-IAP-JWT-Assertion` and `X-Goog-Authenticated-User-Email`
 * at the edge before traffic reaches this container.
 */
function extractVerifiedIapUserId(req: NextRequest): string | null {
  const assertion = req.headers.get("x-goog-iap-jwt-assertion")?.trim();
  if (assertion) {
    const claims = decodeJwtPayload(assertion);
    if (claims) {
      const iss = typeof claims.iss === "string" ? claims.iss : "";
      if (iss && iss !== "https://cloud.google.com/iap") {
        console.warn("[copilotkit] Ignoring IAP JWT with unexpected issuer");
        return null;
      }
      if (
        iapExpectedAudience &&
        claims.aud !== iapExpectedAudience
      ) {
        console.warn("[copilotkit] Ignoring IAP JWT with mismatched audience");
        return null;
      }
      if (
        typeof claims.exp === "number" &&
        claims.exp * 1000 < Date.now()
      ) {
        console.warn("[copilotkit] Ignoring expired IAP JWT");
        return null;
      }
      const identity =
        (typeof claims.email === "string" && claims.email.trim()) ||
        (typeof claims.sub === "string" && claims.sub.trim()) ||
        "";
      if (identity) {
        return identity.slice(0, 128);
      }
    }
  }

  const rawEmail = req.headers
    .get("x-goog-authenticated-user-email")
    ?.trim();
  if (rawEmail) {
    const cleaned = rawEmail.replace(/^accounts\.google\.com:/i, "").trim();
    if (cleaned) {
      return cleaned.slice(0, 128);
    }
  }

  const rawId = req.headers.get("x-goog-authenticated-user-id")?.trim();
  if (rawId) {
    const cleaned = rawId.replace(/^accounts\.google\.com:/i, "").trim();
    if (cleaned) {
      return cleaned.slice(0, 128);
    }
  }

  return null;
}

function extractServerSideUserAccessToken(req: NextRequest): string | null {
  if (!upstreamUserTokenHeader) {
    return null;
  }
  const raw = req.headers.get(upstreamUserTokenHeader)?.trim();
  if (!raw) {
    return null;
  }
  return raw.replace(/^Bearer\s+/i, "").trim() || null;
}

async function getCloudRunIdToken(targetUrl: string): Promise<string | null> {
  if (!targetUrl.startsWith("https://")) {
    return null;
  }

  const now = Date.now();
  if (cachedIdToken && now < cachedIdToken.expiresAtMs) {
    return cachedIdToken.token;
  }

  const audience = new URL(targetUrl).origin;
  const metadataUrl =
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity" +
    `?audience=${encodeURIComponent(audience)}`;

  try {
    const resp = await fetch(metadataUrl, {
      headers: { "Metadata-Flavor": "Google" },
      cache: "no-store",
    });
    if (!resp.ok) {
      console.warn(
        `[copilotkit] Metadata server returned ${resp.status} while fetching OIDC ID token`
      );
      return null;
    }
    const token = (await resp.text()).trim();
    if (!token) {
      return null;
    }
    // Cloud Run ID tokens are valid for 1 hour; refresh after 45 minutes.
    cachedIdToken = {
      token,
      expiresAtMs: now + 45 * 60 * 1000,
    };
    return token;
  } catch (err) {
    console.warn("[copilotkit] Skipping metadata OIDC token lookup:", err);
    return null;
  }
}

function createMiddlewareFetch(
  idToken: string | null,
  verifiedUserId: string | null,
  userAccessToken: string | null
): typeof fetch {
  return async (input, init) => {
    const outgoingHeaders = new Headers(init?.headers);
    // Strip inbound Cloud Run / IAP auth headers and any client-spoofed identity headers.
    // Cloud Run prioritizes X-Serverless-Authorization over Authorization, so forwarding
    // IAP's token (scoped to the frontend) causes 401s on the middleware.
    for (const key of Array.from(outgoingHeaders.keys())) {
      const lower = key.toLowerCase();
      if (
        lower === "x-serverless-authorization" ||
        lower === "x-ag-ui-user-id" ||
        lower === "x-ag-ui-user-access-token" ||
        lower.startsWith("x-goog-") ||
        lower.startsWith("x-cloud-")
      ) {
        outgoingHeaders.delete(key);
      }
    }
    if (idToken) {
      outgoingHeaders.set("Authorization", `Bearer ${idToken}`);
    }
    if (verifiedUserId) {
      outgoingHeaders.set("X-Ag-Ui-User-Id", verifiedUserId);
    }
    if (userAccessToken) {
      outgoingHeaders.set("X-Ag-Ui-User-Access-Token", userAccessToken);
    }

    const resp = await fetch(input, { ...init, headers: outgoingHeaders });
    if (!resp.ok) {
      console.error(
        `[copilotkit] Middleware returned HTTP ${resp.status} ` +
          `(idTokenPresent=${Boolean(idToken)}, userIdPresent=${Boolean(verifiedUserId)}, ` +
          `headerKeys=${Array.from(outgoingHeaders.keys()).join(",")})`
      );
    }
    return resp;
  };
}

export const POST = async (req: NextRequest) => {
  const idToken = await getCloudRunIdToken(middlewareUrl);
  const verifiedUserId = extractVerifiedIapUserId(req);
  const userAccessToken = extractServerSideUserAccessToken(req);

  const headers: Record<string, string> = idToken
    ? { Authorization: `Bearer ${idToken}` }
    : {};

  const sgb7000Agent = new HttpAgent({
    url: middlewareUrl,
    headers,
    fetch: createMiddlewareFetch(idToken, verifiedUserId, userAccessToken),
  });

  const runtime = new CopilotRuntime({
    agents: {
      sgb7000: sgb7000Agent,
    },
    forwardHeaders: {
      deny: [
        "authorization",
        "x-serverless-authorization",
        "x-ag-ui-user-id",
        "x-ag-ui-user-access-token",
      ],
      denyPrefixes: ["x-goog-", "x-cloud-", "x-forwarded-"],
    },
  });

  const { handleRequest } = copilotRuntimeNextJSAppRouterEndpoint({
    runtime,
    serviceAdapter: new ExperimentalEmptyAdapter(),
    endpoint: "/api/copilotkit",
  });

  return handleRequest(req);
};
