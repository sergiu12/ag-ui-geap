#!/usr/bin/env bash
# Deploy AG-UI Middleware (IAM-protected) and CopilotKit Frontend (org-only IAP)
# to Google Cloud Run.
#
# Configuration is read from deploy/.env (copy deploy/.env.example to start),
# or from the file named in ENV_FILE. Variables already set in the shell
# take precedence over values in the file.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${ENV_FILE:-${SCRIPT_DIR}/.env}"

if [[ -f "${ENV_FILE}" ]]; then
  echo "==> Loading configuration from ${ENV_FILE}"
  while IFS= read -r line || [[ -n "${line}" ]]; do
    line="${line%$'\r'}"
    [[ -z "${line}" || "${line}" =~ ^[[:space:]]*# ]] && continue
    line="${line#export }"
    key="${line%%=*}"
    value="${line#*=}"
    key="${key//[[:space:]]/}"
    [[ "${key}" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || continue
    # Strip one pair of surrounding quotes.
    if [[ "${value}" =~ ^\"(.*)\"$ || "${value}" =~ ^\'(.*)\'$ ]]; then
      value="${BASH_REMATCH[1]}"
    fi
    # Shell environment wins over the file.
    if [[ -z "${!key+x}" ]]; then
      export "${key}=${value}"
    fi
  done < "${ENV_FILE}"
elif [[ -n "${ENV_FILE:-}" && "${ENV_FILE}" != "${SCRIPT_DIR}/.env" ]]; then
  echo "ERROR: ENV_FILE=${ENV_FILE} not found." >&2
  exit 1
fi

missing=()
for var in PROJECT_ID ORG_DOMAIN RESOURCE_NAME; do
  if [[ -z "${!var:-}" ]]; then
    missing+=("${var}")
  fi
done
if (( ${#missing[@]} > 0 )); then
  echo "ERROR: missing required configuration: ${missing[*]}" >&2
  echo "       Copy deploy/.env.example to deploy/.env and fill it in, or export them." >&2
  exit 1
fi

REGION="${REGION:-us-central1}"
MIDDLEWARE_SERVICE="${MIDDLEWARE_SERVICE:-ag-ui-geap-middleware}"
FRONTEND_SERVICE="${FRONTEND_SERVICE:-ag-ui-geap-frontend}"
BUILD_SERVICE_ACCOUNT="${BUILD_SERVICE_ACCOUNT:-}"
MIDDLEWARE_SERVICE_ACCOUNT="${MIDDLEWARE_SERVICE_ACCOUNT:-}"
FRONTEND_SERVICE_ACCOUNT="${FRONTEND_SERVICE_ACCOUNT:-}"
SESSION_STORE="${SESSION_STORE:-firestore}"
SESSION_FIRESTORE_DATABASE="${SESSION_FIRESTORE_DATABASE:-(default)}"
SESSION_FIRESTORE_COLLECTION="${SESSION_FIRESTORE_COLLECTION:-ag_ui_geap_sessions}"
SESSION_GCS_BUCKET="${SESSION_GCS_BUCKET:-}"
SESSION_GCS_PREFIX="${SESSION_GCS_PREFIX:-sessions}"
SESSION_REDIS_URL="${SESSION_REDIS_URL:-}"
SESSION_STATELESS_SECRET="${SESSION_STATELESS_SECRET:-}"

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)')"

echo "==> Project: ${PROJECT_ID} (number: ${PROJECT_NUMBER}), Region: ${REGION}"
echo "==> Org Domain for IAP: domain:${ORG_DOMAIN}"
echo "==> Agent Runtime ReasoningEngine: ${RESOURCE_NAME}"

BUILD_SA_ARGS=()
if [[ -n "${BUILD_SERVICE_ACCOUNT}" ]]; then
  build_sa="${BUILD_SERVICE_ACCOUNT#/}"
  if [[ "${build_sa}" =~ ^projects/[^/[:space:]]+/serviceAccounts/[^/@[:space:]]+@[^/@[:space:]]+$ ]]; then
    BUILD_SA_RESOURCE="${build_sa}"
  elif [[ "${build_sa}" =~ ^[^/@:[:space:]]+@([^/.[:space:]]+)\.iam\.gserviceaccount\.com$ ]]; then
    BUILD_SA_RESOURCE="projects/${BASH_REMATCH[1]}/serviceAccounts/${build_sa}"
  elif [[ "${build_sa}" =~ ^[^/@:[:space:]]+@[^/@[:space:]]+$ ]]; then
    BUILD_SA_RESOURCE="projects/${PROJECT_ID}/serviceAccounts/${build_sa}"
  else
    echo "ERROR: Invalid BUILD_SERVICE_ACCOUNT='${BUILD_SERVICE_ACCOUNT}'. Expected an email or 'projects/<project>/serviceAccounts/<email>'." >&2
    exit 1
  fi
  BUILD_SA_ARGS=("--build-service-account=${BUILD_SA_RESOURCE}")
  echo "==> Cloud Build SA: ${BUILD_SA_RESOURCE}"
fi

MW_SA_ARGS=()
if [[ -n "${MIDDLEWARE_SERVICE_ACCOUNT}" ]]; then
  MW_SA_ARGS=("--service-account=${MIDDLEWARE_SERVICE_ACCOUNT}")
fi
FE_SA_ARGS=()
if [[ -n "${FRONTEND_SERVICE_ACCOUNT}" ]]; then
  FE_SA_ARGS=("--service-account=${FRONTEND_SERVICE_ACCOUNT}")
fi

MIDDLEWARE_ENV="AG_UI_GEAP_MODE=geap,AG_UI_GEAP_RESOURCE_NAME=${RESOURCE_NAME},AG_UI_GEAP_SESSION_STORE=${SESSION_STORE},AG_UI_GEAP_TRUST_FORWARDED_USER_ID=false"
case "${SESSION_STORE}" in
  firestore)
    MIDDLEWARE_ENV="${MIDDLEWARE_ENV},AG_UI_GEAP_SESSION_FIRESTORE_PROJECT=${PROJECT_ID},AG_UI_GEAP_SESSION_FIRESTORE_DATABASE=${SESSION_FIRESTORE_DATABASE},AG_UI_GEAP_SESSION_FIRESTORE_COLLECTION=${SESSION_FIRESTORE_COLLECTION}"
    ;;
  gcs)
    if [[ -z "${SESSION_GCS_BUCKET}" ]]; then
      echo "ERROR: SESSION_STORE=gcs requires SESSION_GCS_BUCKET to be set." >&2
      exit 1
    fi
    MIDDLEWARE_ENV="${MIDDLEWARE_ENV},AG_UI_GEAP_SESSION_GCS_BUCKET=${SESSION_GCS_BUCKET},AG_UI_GEAP_SESSION_GCS_PREFIX=${SESSION_GCS_PREFIX}"
    ;;
  redis)
    if [[ -z "${SESSION_REDIS_URL}" ]]; then
      echo "ERROR: SESSION_STORE=redis requires SESSION_REDIS_URL to be set." >&2
      exit 1
    fi
    MIDDLEWARE_ENV="${MIDDLEWARE_ENV},AG_UI_GEAP_SESSION_REDIS_URL=${SESSION_REDIS_URL}"
    ;;
  stateless)
    if [[ -n "${SESSION_STATELESS_SECRET}" ]]; then
      MIDDLEWARE_ENV="${MIDDLEWARE_ENV},AG_UI_GEAP_SESSION_STATELESS_SECRET=${SESSION_STATELESS_SECRET}"
    fi
    ;;
esac

echo ""
echo "==> [1/4] Deploying ${MIDDLEWARE_SERVICE} (IAM-authenticated, session_store=${SESSION_STORE})..."
gcloud run deploy "${MIDDLEWARE_SERVICE}" \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --source="${REPO_ROOT}/middleware" \
  ${MW_SA_ARGS[@]+"${MW_SA_ARGS[@]}"} \
  ${BUILD_SA_ARGS[@]+"${BUILD_SA_ARGS[@]}"} \
  --no-allow-unauthenticated \
  --set-env-vars="${MIDDLEWARE_ENV}" \
  --quiet

MIDDLEWARE_URL="$(gcloud run services describe "${MIDDLEWARE_SERVICE}" \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --format='value(status.url)')"
echo "    Middleware URL: ${MIDDLEWARE_URL}"

echo ""
echo "==> [2/4] Deploying ${FRONTEND_SERVICE} with Cloud Run native IAP..."
gcloud beta run deploy "${FRONTEND_SERVICE}" \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --source="${REPO_ROOT}/frontend" \
  ${FE_SA_ARGS[@]+"${FE_SA_ARGS[@]}"} \
  ${BUILD_SA_ARGS[@]+"${BUILD_SA_ARGS[@]}"} \
  --iap \
  --no-allow-unauthenticated \
  --set-env-vars="AG_UI_MIDDLEWARE_URL=${MIDDLEWARE_URL}/agent" \
  --quiet

FRONTEND_URL="$(gcloud run services describe "${FRONTEND_SERVICE}" \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --format='value(status.url)')"
echo "    Frontend URL: ${FRONTEND_URL}"

FRONTEND_SA="$(gcloud run services describe "${FRONTEND_SERVICE}" \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --format='value(spec.template.spec.serviceAccountName)')"
if [[ -z "${FRONTEND_SA}" ]]; then
  FRONTEND_SA="${PROJECT_NUMBER}-compute@developer.gserviceaccount.com"
fi
echo "    Frontend runtime SA: ${FRONTEND_SA}"

echo ""
echo "==> [3/4] Configuring Cloud Run service-to-service & IAP invoker IAM..."
gcloud run services add-iam-policy-binding "${MIDDLEWARE_SERVICE}" \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --member="serviceAccount:${FRONTEND_SA}" \
  --role="roles/run.invoker" \
  --quiet

gcloud run services add-iam-policy-binding "${FRONTEND_SERVICE}" \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --member="serviceAccount:service-${PROJECT_NUMBER}@gcp-sa-iap.iam.gserviceaccount.com" \
  --role="roles/run.invoker" \
  --quiet

echo ""
echo "==> [4/4] Restricting IAP access on ${FRONTEND_SERVICE} to domain:${ORG_DOMAIN}..."
gcloud beta iap web add-iam-policy-binding \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --resource-type=cloud-run \
  --service="${FRONTEND_SERVICE}" \
  --member="domain:${ORG_DOMAIN}" \
  --role="roles/iap.httpsResourceAccessor" \
  --quiet

echo ""
echo "✅ Deployment complete!"
echo "   Frontend (IAP org-only): ${FRONTEND_URL}"
echo "   Middleware (IAM-only):   ${MIDDLEWARE_URL}"
