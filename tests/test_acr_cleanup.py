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
INDEX = "sha256:" + "c" * 64
NESTED_INDEX = "sha256:" + "d" * 64
TAG = "1" * 40
IMAGE_TYPE = "application/vnd.oci.image.manifest.v1+json"
INDEX_TYPE = "application/vnd.oci.image.index.v1+json"


def manifest(digest, *, tags=None, media_type=IMAGE_TYPE, updated="2025-01-01T00:00:00Z"):
    return {"digest": digest, "tags": tags, "mediaType": media_type, "lastUpdateTime": updated}


def index_body(*children):
    return {"schemaVersion": 2, "mediaType": INDEX_TYPE, "manifests": [{"digest": child} for child in children]}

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
    "acr manifest list-metadata")
      if [[ " $* " == *" --top 1000 "* ]]; then cat capped-manifests.json; else cat manifests.json; fi
      return ;;
    "acr manifest show") cat "${args[6]#*@}.json"; return ;;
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


def run_cleanup(*, fail_at="", in_use_by="", reference="", metadata=None, bodies=None):
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        if metadata is None:
            metadata = [manifest(ACTIVE, tags=[TAG]), manifest(UNUSED, tags=["2" * 40])]
        (root / "manifests.json").write_text(json.dumps(metadata))
        (root / "capped-manifests.json").write_text(json.dumps(metadata[:1000]))
        for digest, body in (bodies or {}).items():
            (root / f"{digest}.json").write_text("" if body is None else json.dumps(body))
        (root / "deletes").touch()
        env = dict(PATH=os.environ["PATH"], HOME=str(root), ACR="example", LOGIN="example.invalid", RG="rg-fixture",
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

    def test_retains_descendants_of_nested_indexes_across_metadata_shapes(self):
        typed_parent = manifest(INDEX, tags=["latest"], media_type=INDEX_TYPE)
        untyped_parent = {field: value for field, value in typed_parent.items() if field != "mediaType"}
        bodies = {INDEX: index_body(NESTED_INDEX), NESTED_INDEX: index_body(ACTIVE)}
        for parent in (typed_parent, untyped_parent, {**untyped_parent, "references": [{"digest": NESTED_INDEX}]}):
            with self.subTest(parent=parent):
                metadata = [parent, manifest(NESTED_INDEX, media_type=INDEX_TYPE), manifest(ACTIVE), manifest(UNUSED)]
                result, deletes = run_cleanup(metadata=metadata, bodies=bodies)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(deletes, [f"{REPO}@{UNUSED}"], result.stdout)

    def test_retains_children_whose_kept_parent_is_beyond_the_first_thousand(self):
        recent = [manifest(f"sha256:{i:064x}", updated="2026-01-02T00:00:01Z") for i in range(999)]
        metadata = recent + [manifest(ACTIVE), manifest(INDEX, tags=["latest"], media_type=INDEX_TYPE,
                                                      updated="2024-01-01T00:00:00Z"), manifest(UNUSED)]

        result, deletes = run_cleanup(metadata=metadata, bodies={INDEX: index_body(ACTIVE)})

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(deletes, [f"{REPO}@{UNUSED}"], result.stdout)

    def test_incomplete_index_inventory_stops_deletion(self):
        metadata = [manifest(INDEX, tags=["latest"], media_type=INDEX_TYPE), manifest(UNUSED)]
        for bodies in ({}, {INDEX: None}, {INDEX: {"schemaVersion": 2}}, {INDEX: index_body(ACTIVE)}):
            with self.subTest(bodies=bodies):
                result, deletes = run_cleanup(metadata=metadata, bodies=bodies)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(deletes, [], result.stdout)

    def test_invalid_manifest_metadata_stops_deletion(self):
        for invalid in (manifest(ACTIVE, updated="unknown"), manifest(UNUSED), {"digest": ACTIVE}):
            with self.subTest(invalid=invalid):
                result, deletes = run_cleanup(metadata=[manifest(UNUSED), invalid])
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(deletes, [], result.stdout)
