#!/usr/bin/env bash
set -euo pipefail

RG="rg-cc-assignment4"
LOC="francecentral"

STORAGE=$(az storage account list -g "$RG" --query "[0].name" -o tsv)
COSMOS=$(az cosmosdb list -g "$RG" --query "[0].name" -o tsv)
SUFFIX="${STORAGE#stccassign4}"
CAE="cae-cc-assign4"
APP="api-cc-assign4-${SUFFIX}"
AI_LANG="ailang-cc-assign4-${SUFFIX}"

echo "Reusing existing Storage ($STORAGE) and Cosmos DB ($COSMOS) in $RG..."

echo "4/6 Creating Azure AI Foundry Language service (Summarization + Key Phrase Extraction)..."
az cognitiveservices account create \
  -n "$AI_LANG" -g "$RG" -l "$LOC" \
  --kind TextAnalytics --sku S --custom-domain "$AI_LANG" --yes -o none

echo "5/6 Creating Container App with System-Assigned Managed Identity..."
az provider register --namespace Microsoft.App --wait
az containerapp env create -n "$CAE" -g "$RG" -l "$LOC" -o none
az containerapp create \
  -n "$APP" -g "$RG" --environment "$CAE" \
  --image mcr.microsoft.com/azuredocs/containerapps-helloworld:latest \
  --target-port 8000 --ingress external \
  --system-assigned -o none

PRINCIPAL_ID=$(az containerapp show -n "$APP" -g "$RG" --query identity.principalId -o tsv)

echo "6/6 Assigning RBAC Managed Identity roles (zero keys/secrets)..."
STORAGE_ID=$(az storage account show -n "$STORAGE" -g "$RG" --query id -o tsv)
AI_ID=$(az cognitiveservices account show -n "$AI_LANG" -g "$RG" --query id -o tsv)

az role assignment create --assignee-object-id "$PRINCIPAL_ID" --assignee-principal-type ServicePrincipal \
  --role "Storage Blob Data Contributor" --scope "$STORAGE_ID" -o none
az role assignment create --assignee-object-id "$PRINCIPAL_ID" --assignee-principal-type ServicePrincipal \
  --role "Cognitive Services User" --scope "$AI_ID" -o none
az cosmosdb sql role assignment create \
  --account-name "$COSMOS" --resource-group "$RG" \
  --role-definition-id "00000000-0000-0000-0000-000000000002" \
  --principal-id "$PRINCIPAL_ID" --scope "/" -o none

# Clean up unused empty OpenAI shell account if present
OLD_OAI=$(az cognitiveservices account list -g "$RG" --query "[?kind=='OpenAI'].name" -o tsv)
if [ -n "$OLD_OAI" ]; then
  az cognitiveservices account delete -n "$OLD_OAI" -g "$RG" -o none || true
fi

cat << ENVEOF > .env.deploy
RG=$RG
LOC=$LOC
STORAGE_ACCOUNT=$STORAGE
COSMOS_ENDPOINT=https://${COSMOS}.documents.azure.com:443/
AI_ENDPOINT=https://${AI_LANG}.cognitiveservices.azure.com/
APP_NAME=$APP
ENVEOF

echo "DONE! Saved resource endpoints to .env.deploy:"
cat .env.deploy
