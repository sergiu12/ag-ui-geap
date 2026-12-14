# Security Policy

## Reporting a Vulnerability

If you discover a security vulnerability in `ag-ui-geap`, please report it privately rather than opening a public GitHub issue:

- Use **GitHub Private Vulnerability Reporting** under the repository's **Security → Advisories → Report a vulnerability** tab.
- Include a clear description of the issue, reproduction steps, and any suggested mitigation.

Reports are handled on a best-effort basis. Please allow reasonable time for a fix before any public disclosure.

## Important Notice

This repository is provided "as-is" as a demonstration and open-source community project. It is not a Google product or service and is **not** eligible for the Google Open Source Software Vulnerability Rewards Program (VRP).

## Security Design Defaults (`v0.4.0+`)

- **`AG_UI_GEAP_TRUST_FORWARDED_USER_ID` defaults to `false`**: Client-supplied `forwardedProps.user_id` values are ignored unless explicitly opted in. Pass verified user identity from an IAM-authenticated caller via `X-Ag-Ui-User-Id`.
- **`AG_UI_GEAP_CORS_ALLOW_ORIGINS` defaults to `[]`**: Cross-origin requests are not permitted unless explicit origins are configured.
- **Ephemeral user OAuth2 tokens**: `AG_UI_GEAP_USER_TOKEN_STATE_KEY` enforces the ADK `temp:` prefix so user tokens are never persisted in session history, and outbound `temp:*` state deltas and `adk_request_credential` secrets (`client_secret`, `access_token`, `refresh_token`) are redacted before reaching browsers.
