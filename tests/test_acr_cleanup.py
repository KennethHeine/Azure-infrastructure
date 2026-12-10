"""Exercise the reusable workflow's cleanup step with an offline Azure CLI."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/container-app-deploy-app.yml"
STEP = WORKFLOW.read_text().split("      - name: Delete stale images (keeping anything in use)\n", 1)[1]
CLEANUP = textwrap.dedent(STEP.split("        run: |\n", 1)[1].split("\n      - name:", 1)[0])
REPO = "fixture/app"
ACTIVE = "sha256:" + "a" * 64
UNUSED = "sha256:" + "b" * 64
TAG = "1" * 40

# Override az in the shell that executes the workflow. No account or network is used.
FAKES = """
date() { echo 2026-01-02T00:00:00; }
az() {
  local query='' kind=''
  local -a args=("$@")
  for ((i=0; i<${#args[@]}; i++)); do
    if [[ "${args[i]}" == --query ]]; then query="${args[i+1]}"; fi
  done
  case "$1 $2 $3" in
    "acr show-usage -n") echo 0; return ;;
    "containerapp list -g") kind=apps ;;
    "containerapp revision list") kind=revision ;;
    "container list -g") kind=aci ;;
    "containerapp job list") kind=job ;;
    "acr manifest list-metadata") cat manifests.json; return ;;
    "acr repository delete") echo "${args[6]}" >> deletes; return ;;
    *) echo "Unexpected az command: $*" >&2; return 90 ;;
  esac
  if [[ "$query" == *initContainers* ]]; then kind="$kind-init"; fi
  if [[ "$kind" == "$FAIL_AT" ]]; then return 42; fi
  if [[ "$kind" == apps ]]; then echo sample-app; fi
  if [[ "$kind" == "$IN_USE_BY" ]]; then echo "$REFERENCE"; fi
  return 0
}
"""


def run_cleanup(*, fail_at="", in_use_by="", reference=""):
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        metadata = [
            {"digest": digest, "tags": [tag], "mediaType": "application/vnd.oci.image.manifest.v1+json",
             "lastUpdateTime": "2025-01-01T00:00:00Z"}
            for digest, tag in [(ACTIVE, TAG), (UNUSED, "2" * 40)]
        ]
        (root / "manifests.json").write_text(json.dumps(metadata))
        (root / "deletes").touch()
        env = dict(os.environ, ACR="example", LOGIN="example.invalid", RG="rg-fixture",
                   SHARED_ACR="true", IMAGE_REPO=REPO, EXTRA_IMAGES="[]", KEEP="0",
                   FAIL_AT=fail_at, IN_USE_BY=in_use_by, REFERENCE=reference)
        result = subprocess.run(["bash", "-c", FAKES + CLEANUP], cwd=root, env=env,
                                capture_output=True, text=True, timeout=15)
        return result, (root / "deletes").read_text().splitlines()


class AcrCleanupTests(unittest.TestCase):
    def test_inventory_errors_stop_all_deletes(self):
        for kind in ("apps", "revision", "revision-init", "aci", "aci-init", "job", "job-init"):
            with self.subTest(kind=kind):
                result, deletes = run_cleanup(fail_at=kind)
                self.assertEqual(deletes, [], result.stdout)
                self.assertEqual(result.returncode, 42, result.stderr)

    def test_regular_and_init_containers_retain_referenced_images(self):
        for kind in ("revision", "revision-init", "aci", "aci-init", "job", "job-init"):
            with self.subTest(kind=kind):
                result, deletes = run_cleanup(in_use_by=kind, reference=f"example.invalid/{REPO}:{TAG}")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(deletes, [f"{REPO}@{UNUSED}"], result.stdout)

    def test_an_image_pinned_by_digest_survives_even_if_the_tag_has_moved(self):
        for suffix in (f"@{ACTIVE}", f":old-tag@{ACTIVE}"):
            with self.subTest(suffix=suffix):
                result, deletes = run_cleanup(in_use_by="revision", reference=f"example.invalid/{REPO}{suffix}")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(deletes, [f"{REPO}@{UNUSED}"], result.stdout)
