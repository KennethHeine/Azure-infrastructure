extension microsoftGraphV1

targetScope = 'resourceGroup'

@description('Create only the app on the first pass. Enable the SP after app identity and ownership readback.')
param provisionPrincipal bool = false

resource application 'Microsoft.Graph/applications@v1.0' = {
  uniqueName: 'codex-azure-infrastructure-reader'
  displayName: 'sp-codex-azure-infrastructure-reader'
  signInAudience: 'AzureADMyOrg'
  isFallbackPublicClient: false
  requiredResourceAccess: []
  identifierUris: []
  appRoles: []
  api: { requestedAccessTokenVersion: 2, oauth2PermissionScopes: [] }
}

resource principal 'Microsoft.Graph/servicePrincipals@v1.0' = if (provisionPrincipal) {
  appId: application.appId
  accountEnabled: true
}

output tenantId string = subscription().tenantId
output applicationClientId string = application.appId
output applicationObjectId string = application.id
output servicePrincipalObjectId string? = provisionPrincipal ? principal!.id : null
