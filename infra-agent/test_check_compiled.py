"""Synthetic ARM fixtures exercise the verifier independently of Bicep restore."""
import unittest

from check_compiled import check


def fixture():
    extension = "microsoftGraphV1"
    return {
        "imports": {extension: {"provider": "MicrosoftGraph", "version": "1.0.0"}},
        "parameters": {"provisionPrincipal": {"type": "bool", "defaultValue": False}},
        "resources": {
            "application": {
                "import": extension,
                "type": "Microsoft.Graph/applications@v1.0",
                "properties": {
                    "uniqueName": "codex-azure-infrastructure-reader",
                    "displayName": "sp-codex-azure-infrastructure-reader",
                    "signInAudience": "AzureADMyOrg",
                    "isFallbackPublicClient": False,
                    "requiredResourceAccess": [],
                    "identifierUris": [],
                    "appRoles": [],
                    "api": {"requestedAccessTokenVersion": 2, "oauth2PermissionScopes": []},
                },
            },
            "principal": {
                "import": extension,
                "type": "Microsoft.Graph/servicePrincipals@v1.0",
                "condition": "[parameters('provisionPrincipal')]",
                "dependsOn": ["application"],
                "properties": {"appId": "[reference('application').appId]", "accountEnabled": True},
            },
        },
        "outputs": dict.fromkeys((
            "tenantId", "applicationClientId", "applicationObjectId", "servicePrincipalObjectId"
        ), {}),
    }


class CompiledInventoryTests(unittest.TestCase):
    def test_expected_inventory(self):
        check(fixture())

    def test_rejects_unexpected_resources(self):
        for resource_type in ("Microsoft.Graph/applications/federatedIdentityCredentials",
                              "Microsoft.Authorization/roleAssignments"):
            with self.subTest(resource_type=resource_type):
                template = fixture()
                template["resources"]["extra"] = {"type": resource_type}
                with self.assertRaises(ValueError):
                    check(template)

    def test_rejects_permissions_credentials_and_multitenancy(self):
        for field, value in (("requiredResourceAccess", [{}]), ("keyCredentials", [{}]),
                             ("signInAudience", "AzureADMultipleOrgs")):
            with self.subTest(field=field):
                template = fixture()
                template["resources"]["application"]["properties"][field] = value
                with self.assertRaises(ValueError):
                    check(template)

    def test_rejects_wrong_sp_or_unconditional_bootstrap(self):
        template = fixture()
        template["resources"]["principal"]["properties"]["appId"] = "unexpected"
        with self.assertRaises(ValueError):
            check(template)
        template = fixture()
        template["parameters"]["provisionPrincipal"]["defaultValue"] = True
        with self.assertRaises(ValueError):
            check(template)
