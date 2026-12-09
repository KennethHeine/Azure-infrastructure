"""Validate the exact resource inventory of the phase 1 ARM template."""
import json
from pathlib import Path
import sys


def require(valid, message):
    if not valid:
        raise ValueError(message)


def check(template):
    require(set(template) <= {
        "$schema", "languageVersion", "contentVersion", "metadata",
        "imports", "extensions", "parameters", "resources", "outputs",
    }, "Unexpected top-level ARM property")
    extension_maps = [template[key] for key in ("imports", "extensions") if key in template]
    require(len(extension_maps) == 1 and set(extension_maps[0]) == {"microsoftGraphV1"},
            "Unexpected extension")
    extension = extension_maps[0]["microsoftGraphV1"]
    require(extension in (
        {"provider": "MicrosoftGraph", "version": "1.0.0"},
        {"name": "MicrosoftGraph", "version": "1.0.0"},
    ), "Unexpected Graph provider or version")
    parameters = template["parameters"]
    require(set(parameters) == {"provisionPrincipal"}, "Unexpected parameter")
    parameter = parameters["provisionPrincipal"]
    require(parameter["type"] == "bool" and parameter["defaultValue"] is False,
            "First pass must be application-only")
    resources = template["resources"]
    require(isinstance(resources, dict) and set(resources) == {"application", "principal"},
            "Only the application and service principal are allowed")
    for symbol, expected in (
        ("application", "Microsoft.Graph/applications@v1.0"),
        ("principal", "Microsoft.Graph/servicePrincipals@v1.0"),
    ):
        resource = resources[symbol]
        keys = {"extension", "import", "type", "apiVersion", "properties", "dependsOn"}
        if symbol == "principal":
            keys.add("condition")
        require(set(resource) <= keys, f"Unexpected configuration for {symbol}")
        type_name = resource["type"]
        if "apiVersion" in resource:
            type_name += "@" + resource["apiVersion"]
        require(type_name == expected and
                resource.get("extension", resource.get("import")) == "microsoftGraphV1",
                f"Unexpected resource type or provider for {symbol}")

    application = resources["application"]
    require(application.get("dependsOn", []) == [], "Unexpected application dependency")
    require(application["properties"] == {
        "uniqueName": "codex-azure-infrastructure-reader",
        "displayName": "sp-codex-azure-infrastructure-reader",
        "signInAudience": "AzureADMyOrg",
        "isFallbackPublicClient": False,
        "requiredResourceAccess": [],
        "identifierUris": [],
        "appRoles": [],
        "api": {"requestedAccessTokenVersion": 2, "oauth2PermissionScopes": []},
    }, "Unexpected application properties")
    principal = resources["principal"]
    require(principal.get("condition") == "[parameters('provisionPrincipal')]",
            "SP must be explicitly selected")
    require(principal.get("dependsOn") == ["application"] and principal["properties"] == {
        "appId": "[reference('application').appId]", "accountEnabled": True
    }, "SP must depend on and use the reviewed application")
    require(set(template["outputs"]) == {
        "tenantId", "applicationClientId", "applicationObjectId", "servicePrincipalObjectId"
    }, "Only phase 1 metadata outputs are allowed")


if __name__ == "__main__":
    try:
        check(json.loads(Path(sys.argv[1]).read_text()))
    except (ValueError, KeyError, TypeError) as error:
        raise SystemExit(f"Phase 1 template rejected: {error}") from error
    print("Phase 1 inventory verified: single-tenant app and conditional linked SP")
