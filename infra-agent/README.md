# Infra agent identity, phase 1

This template only declares the Infra agent's single-tenant application and
its service principal. It has no workflow trigger. The principal is created
only when explicitly selected after app readback. The default creates the
application when applied, so validation must stay in a read-only lane.

Use Bicep 0.48.1 and Microsoft Graph extension 1.0.0. Compile the template
and verify the compiled resource inventory is exactly one Graph application
and one conditional service principal. Check empty requested API access,
scopes and app roles, and that the principal's appId comes from the declared
application. Keep generated ARM output out of Git.

## Release gate

Microsoft Graph extensible resources are excluded from ARM what-if support.
An empty what-if is no evidence for either object. Stop before merge or apply
while what-if remains a required gate. A separately approved replacement
uses the compiled inventory plus a non-mutating metadata preflight, if
accepted for the particular release. Two independent reviews of the same
full HEAD, green CI and an isolated authorized target lane remain required.

Use only a reviewed lane in this repository using the existing Azure
deployment identity. The central onboarding workflow reconciles the whole
estate and cannot execute this phase alone. The retired Entra lane is also
unsuitable. The existing deploy identity's Graph and Azure subscription
context must be verified before any write. If existing authorized access is
insufficient, stop. Use an existing approved resource group as the ARM
deployment scope. Never provision a resource group for this operation.

## Staged deployment and rollback

After the release gate, confirm the pinned tenant and Azure subscription
with the authorized deployment context. A separate GET-only preflight
checks the expected deploy client, its current permission, the pinned tenant
and Azure subscription, and the existing resource group. Read the app by
stable unique name and check display-name collisions separately. A verified
absence permits app-only creation after approval. For a resumable app-only
state, require the reviewed app object and client IDs, single-tenant audience,
and the expected app owner, with no linked SP. If the SP already exists,
require the reviewed SP object ID, its expected owner, and its appId match.
Read both owner lists, app and SP credentials, FICs, API permissions and
actual assignments. A 403, ambiguous result or incomplete read stops the
operation. Repeated runs preserve approved IDs. Unexpected credentials,
roles, Graph grants or trust stop the operation without repairs.

First apply with the SP disabled. Verify tenant, client ID, application object
ID, and ownership. Let Entra replicate before a separately controlled second
pass with the SP enabled. Verify the same app ID, the service principal object
ID, each object's owners, and the absence of app grants, credentials,
federation, and Azure role assignments. Record the verification privately.
If a write fails or is uncertain, inspect exact live objects and deployment
history before retrying.

If rollback is needed, identify only objects created by this revision and
confirm no dependents or later federation. With separate authorization,
remove the exact service principal and application and verify both are gone.
A revert in Git does not remove live tenant objects.

After phase 1 is verified, use the existing Infra Cloud environment for the
separate OIDC connection. Handle its exact claims and FIC in a separate
reviewed change. Resource access and transport verification are later gates.

[Staged Homelab bootstrap pattern](https://github.com/KennethHeine/homelab/blob/main/docs/homelab-automation-cloud.md)
[Microsoft Graph what-if limitations](https://learn.microsoft.com/en-us/graph/templates/bicep/limitations)
