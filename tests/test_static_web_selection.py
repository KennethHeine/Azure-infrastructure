"""Exercise the reusable workflows' target selection with a fake Azure CLI."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
APP = (WORKFLOWS / "static-web-deploy.yml").read_text()
INFRA = (WORKFLOWS / "static-web-deploy-infra.yml").read_text()
UPLOAD, CLOSE = APP.split("      - name: Fetch SWA deployment token\n")[1:]
UPLOAD = UPLOAD.split("\n      - name:", 1)[0]
CLOSE = CLOSE.split("\n      - name:", 1)[0]
TOKEN_STEP = textwrap.dedent(UPLOAD.split("        run: &fetch_swa_token |\n", 1)[1])
DEPLOY_STEP = textwrap.dedent(INFRA.split("      - name: Deploy Bicep\n", 1)[1]
                             .split("\n      - name:", 1)[0].split("        run: |\n", 1)[1])
SUMMARY_STEP = textwrap.dedent(INFRA.split("      - name: Output Static Web App details\n", 1)[1]
                              .split("        run: |\n", 1)[1])
TOKEN = "synthetic-site-deployment-key"
ALPHA = {"name": "site-alpha", "defaultHostname": "alpha.example.invalid"}
BETA = {"name": "site-beta", "defaultHostname": "beta.example.invalid"}

FAKE_AZ = r"""
az() {
  local name='' rg='' query='' output='' action=''
  while (($#)); do
    case "$1" in
      --name) name="$2"; shift 2 ;;
      --resource-group) rg="$2"; shift 2 ;;
      --query) query="$2"; shift 2 ;;
      -o) output="$2"; shift 2 ;;
      list|show|create|staticwebapp|secrets|deployment|group) action+="$1 "; shift ;;
      *) shift ;;
    esac
  done
  case "$action" in
    'staticwebapp list ')
      printf 'list:%s\n' "$rg" >> trace
      [[ "$output" == json && -z "$query" ]] || return 90
      cat sites.json ;;
    'staticwebapp secrets list ')
      printf 'token:%s/%s\n' "$rg" "$name" >> trace
      [[ "$query" == properties.apiKey && "$output" == tsv ]] || return 90
      printf '%s\n' "$FIXTURE_TOKEN" ;;
    'deployment group create ')
      printf 'deploy:%s\n' "$rg" >> trace
      [[ "$query" == '{staticWebAppName:properties.outputs.staticWebAppName}' && "$output" == json ]] || return 90
      jq '{staticWebAppName: .properties.outputs.staticWebAppName}' deployment.json ;;
    'staticwebapp show ')
      printf 'show:%s/%s\n' "$rg" "$name" >> trace
      [[ "$query" == defaultHostname && "$output" == tsv ]] || return 90
      jq -er --arg name "$name" '.[] | select(.name == $name) | .defaultHostname' sites.json ;;
    *) return 90 ;;
  esac
}
"""


class StaticWebSelectionTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.output = self.root / "output"
        self.summary = self.root / "summary"
        self.trace = self.root / "trace"
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.root),
                    "RESOURCE_GROUP": "rg-explicit", "REPOSITORY_NAME": "fixture", "STATIC_WEB_APP_NAME": "",
                    "RG": "rg-explicit", "BICEP_PARAM": "infra/main.bicepparam", "FIXTURE_TOKEN": TOKEN,
                    "GITHUB_OUTPUT": str(self.output), "GITHUB_STEP_SUMMARY": str(self.summary)}

    def run_step(self, script, **environment):
        return subprocess.run(["bash", "-c", FAKE_AZ + script], cwd=self.root,
                              env={**self.env, **environment}, capture_output=True, text=True, timeout=10)

    def set_sites(self, sites):
        (self.root / "sites.json").write_text(json.dumps(sites))
        self.trace.write_text("")
        self.output.unlink(missing_ok=True)
        self.summary.unlink(missing_ok=True)

    def deploy_and_summarize(self, outputs):
        (self.root / "deployment.json").write_text(json.dumps({"properties": {"outputs": outputs}}))
        deployed = self.run_step(DEPLOY_STEP)
        if deployed.returncode:
            return deployed
        key, name = self.output.read_text().strip().split("=", 1)
        self.assertEqual(key, "static_web_app_name")
        return self.run_step(SUMMARY_STEP, STATIC_WEB_APP_NAME=name)

    def test_preview_close_uses_the_same_target_and_token_logic_as_upload(self):
        self.assertIn("env: &swa_target", UPLOAD)
        self.assertIn("inputs.static_web_app_name || vars.STATIC_WEB_APP_NAME", UPLOAD)
        self.assertIn("env: *swa_target", CLOSE)
        self.assertIn("run: *fetch_swa_token", CLOSE)

    def test_configured_name_selects_only_that_site_in_either_list_order(self):
        for sites in ([ALPHA, BETA], [BETA, ALPHA]):
            with self.subTest(sites=sites):
                self.set_sites(sites)
                result = self.run_step(TOKEN_STEP, STATIC_WEB_APP_NAME="SITE-BETA")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(self.trace.read_text().splitlines(), ["list:rg-explicit", "token:rg-explicit/site-beta"])
                self.assertEqual(self.output.read_text().splitlines(), [f"token={TOKEN}", "name=site-beta"])
                self.assertEqual(result.stdout.strip(), f"::add-mask::{TOKEN}")
                self.assertNotIn(TOKEN, result.stderr)

    def test_existing_single_site_callers_keep_the_resource_group_fallback(self):
        self.set_sites([BETA])
        result = self.run_step(TOKEN_STEP, RESOURCE_GROUP="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.trace.read_text().splitlines(), ["list:rg-fixture", "token:rg-fixture/site-beta"])

    def test_ambiguous_missing_or_malformed_site_never_requests_a_token(self):
        for sites, requested in (([ALPHA, BETA], ""), ([ALPHA], "site-beta"), ([], ""),
                                 ([BETA, {"name": "SITE-BETA"}], "site-beta"), ([BETA, None], "site-beta")):
            with self.subTest(sites=sites, requested=requested):
                self.set_sites(sites)
                result = self.run_step(TOKEN_STEP, STATIC_WEB_APP_NAME=requested)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.trace.read_text().splitlines(), ["list:rg-explicit"])
                self.assertFalse(self.output.exists())
                self.assertNotIn(TOKEN, result.stdout + result.stderr)

    def test_empty_or_multiline_token_is_not_exported(self):
        for token in ("", "SYNTHETIC\nMORE"):
            with self.subTest(token=token):
                self.set_sites([BETA])
                result = self.run_step(TOKEN_STEP, FIXTURE_TOKEN=token)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Could not fetch a valid deployment token", result.stdout)
                self.assertNotIn("::add-mask::", result.stdout)
                self.assertFalse(self.output.exists())

    def test_infrastructure_summary_reads_the_current_deployments_site(self):
        self.set_sites([ALPHA, BETA])
        result = self.deploy_and_summarize({"staticWebAppName": {"type": "String", "value": "site-beta"}})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.trace.read_text().splitlines(), ["deploy:rg-explicit", "show:rg-explicit/site-beta"])
        self.assertIn("https://beta.example.invalid", self.summary.read_text())
        self.assertNotIn("site-alpha", self.summary.read_text())

    def test_legacy_template_without_output_requires_exactly_one_site(self):
        for sites in ([], [BETA], [ALPHA, BETA]):
            with self.subTest(sites=sites):
                self.set_sites(sites)
                result = self.deploy_and_summarize({})
                if len(sites) == 1:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(self.trace.read_text().splitlines(),
                                     ["deploy:rg-explicit", "list:rg-explicit", "show:rg-explicit/site-beta"])
                else:
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(self.trace.read_text().splitlines(), ["deploy:rg-explicit", "list:rg-explicit"])
                    self.assertFalse(self.summary.exists())

    def test_incorrect_deployment_output_does_not_fall_back_to_another_site(self):
        for value in ("", "site-missing", None):
            with self.subTest(value=value):
                self.set_sites([BETA])
                result = self.deploy_and_summarize({"staticWebAppName": {"type": "String", "value": value}})
                self.assertNotEqual(result.returncode, 0)
                expected = ["deploy:rg-explicit"]
                if value == "site-missing":
                    expected.append("show:rg-explicit/site-missing")
                self.assertEqual(self.trace.read_text().splitlines(), expected)
                self.assertFalse(self.summary.exists())


if __name__ == "__main__":
    unittest.main()
