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
ARM = "https://management.example.invalid"
JOB_ID = "/subscriptions/00000000-0000-0000-0000-000000000000/resourceGroups/rg-fixture/providers/Microsoft.App/jobs/example-job"
EXECUTIONS = ARM + JOB_ID + "/executions"
FIRST_PAGE = EXECUTIONS + "?api-version=2025-07-01"
SECOND_PAGE = FIRST_PAGE + "&%24skiptoken=second"
EXTERNAL_IMAGE = "other.example.invalid/image:latest"


def manifest(digest, *, tags=None, media_type=IMAGE_TYPE, updated="2025-01-01T00:00:00Z"):
    return {"digest": digest, "tags": tags, "mediaType": media_type, "lastUpdateTime": updated}


def index_body(*children):
    return {"schemaVersion": 2, "mediaType": INDEX_TYPE, "manifests": [{"digest": child} for child in children]}


def template(main=EXTERNAL_IMAGE, init=None):
    result = {"containers": [{"name": "main", "image": main}]}
    if init is not None:
        result["initContainers"] = [{"name": "init", "image": init}]
    return result


def revision(*, active=True, main=EXTERNAL_IMAGE, init=None):
    return {"name": "sample-app--test", "properties": {"active": active, "template": template(main, init)}}


# Override az in the shell that executes the workflow. No account or network is used.
FAKES = """
date() { echo 2026-01-02T00:00:00; }
az() {
  local query='' kind='' output=''
  local -a args=("$@")
  for ((i=0; i<${#args[@]}; i++)); do
    if [[ "${args[i]}" == --query ]]; then query="${args[i+1]}"; fi
    if [[ "${args[i]}" == -o ]]; then output="${args[i+1]}"; fi
  done
  case "$1 $2 $3" in
    "acr show-usage -n") echo 0; return ;;
    "containerapp list -g") kind=apps ;;
    "containerapp revision list")
      [[ " $* " == *" --all "* ]] || return 90
      kind=revision ;;
    "container list -g") kind=aci ;;
    "containerapp job list") kind=jobs ;;
    "cloud show --query") echo "$ARM"; return ;;
    "rest --method get")
      echo "${args[4]}" >> calls
      [[ "$FAIL_AT" != execution ]] || return 42
      jq -er --arg url "${args[4]}" 'if has($url) then .[$url] | tojson else error("unexpected execution URL") end' execution-pages.json
      return ;;
    "acr manifest list-metadata")
      if [[ "${args[6]}" != "$IMAGE_REPO" ]]; then
        jq -er --arg repo "${args[6]}" 'if has($repo) then .[$repo] | tojson else error("unexpected repository") end' extra-manifests.json
      elif [[ " $* " == *" --top 1000 "* ]]; then cat capped-manifests.json; else cat manifests.json; fi
      return ;;
    "acr manifest show") cat "${args[6]#*@}.json"; return ;;
    "acr repository delete") echo "${args[6]}" >> deletes; return ;;
    *) echo "Unexpected az command: $*" >&2; return 90 ;;
  esac
  echo "$kind" >> inventory-reads
  if [[ "$kind" == "$FAIL_AT" ]]; then return 42; fi
  [[ -z "$query" && "$output" == json ]] || return 90
  cat "$kind.json"
}
"""


def run_cleanup(*, fail_at="", in_use_by="", reference="", metadata=None, extra_metadata=None,
                bodies=None, jobs=None, pages=None, calls=None, inventories=None, inventory_reads=None):
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        if metadata is None:
            metadata = [manifest(ACTIVE, tags=[TAG]), manifest(UNUSED, tags=["2" * 40])]
        (root / "manifests.json").write_text(json.dumps(metadata))
        (root / "capped-manifests.json").write_text(json.dumps(metadata[:1000]))
        (root / "extra-manifests.json").write_text(json.dumps(extra_metadata or {}))
        for digest, body in (bodies or {}).items():
            (root / f"{digest}.json").write_text("" if body is None else json.dumps(body))
        workloads = {
            "apps": [{"name": "sample-app", "properties": {"provisioningState": "Succeeded"}}],
            "revision": [revision(main=reference if in_use_by == "revision" else EXTERNAL_IMAGE,
                                  init=reference if in_use_by == "revision-init" else None)],
            "aci": [{"name": "sample-aci", **template(
                reference if in_use_by == "aci" else EXTERNAL_IMAGE,
                reference if in_use_by == "aci-init" else None,
            )}] if in_use_by in ("aci", "aci-init") else [],
            **(inventories or {}),
        }
        for kind, workload in workloads.items():
            (root / f"{kind}.json").write_text(json.dumps(workload))
        if jobs is None:
            jobs = [{"id": JOB_ID, "properties": {"template": template(
                reference if in_use_by == "job" else EXTERNAL_IMAGE,
                reference if in_use_by == "job-init" else None,
            )}}] if in_use_by in ("job", "job-init") else []
        (root / "jobs.json").write_text(json.dumps(jobs))
        (root / "execution-pages.json").write_text(json.dumps({FIRST_PAGE: {"value": []}} if pages is None else pages))
        (root / "calls").touch()
        (root / "deletes").touch()
        (root / "inventory-reads").touch()
        env = dict(PATH=os.environ["PATH"], HOME=str(root), ACR="example", LOGIN="example.invalid", RG="rg-fixture",
                   SHARED_ACR="true", IMAGE_REPO=REPO,
                   EXTRA_IMAGES=json.dumps([{"suffix": repo.removeprefix(REPO)} for repo in (extra_metadata or {})]),
                   KEEP="0",
                   ARM=ARM, FAIL_AT=fail_at)
        result = subprocess.run(["bash", "-c", FAKES + CLEANUP], cwd=root, env=env,
                                capture_output=True, text=True, timeout=15)
        if calls is not None:
            calls.extend((root / "calls").read_text().splitlines())
        if inventory_reads is not None:
            inventory_reads.extend((root / "inventory-reads").read_text().splitlines())
        return result, (root / "deletes").read_text().splitlines()


class AcrCleanupTests(unittest.TestCase):
    def test_inventory_errors_stop_all_deletes(self):
        for kind in ("apps", "revision", "aci", "jobs"):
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

    def test_incomplete_app_revision_and_aci_inventories_stop_all_deletes(self):
        inventory_cases = {
            "apps": [None, [{}], [{"name": None}], [{"name": "sample-app\nsecond-app"}]],
            "revision": [None, [{"properties": {}}], [revision(active=None)],
                         [{"properties": {"active": True}}],
                         [{"properties": {"active": True, "template": {"containers": []}}}],
                         [revision(main=None)],
                         [{"properties": {"active": True, "template": {**template(), "initContainers": [{}]}}}]],
            "aci": [None, [{"name": "sample-aci"}], [{**template(), "containers": None}],
                    [template(main=None)], [{**template(), "initContainers": [{}]}]],
        }
        for kind, values in inventory_cases.items():
            for value in values:
                with self.subTest(kind=kind, value=value):
                    result, deletes = run_cleanup(inventories={kind: value})
                    self.assertNotEqual(result.returncode, 0, result.stdout)
                    self.assertEqual(deletes, [], result.stdout)

    def test_empty_workload_inventories_permit_cleanup(self):
        for inventories in ({"apps": [], "aci": []}, {"revision": [], "aci": []}):
            with self.subTest(inventories=inventories):
                result, deletes = run_cleanup(inventories=inventories)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(deletes, [f"{REPO}@{ACTIVE}", f"{REPO}@{UNUSED}"], result.stdout)

    def test_optional_init_and_inactive_revisions_do_not_block_cleanup(self):
        active = revision(main=f"example.invalid/{REPO}:{TAG}")
        active["properties"]["template"]["initContainers"] = None
        inactive = {"name": "sample-app--inactive", "properties": {"active": False}}
        old_image = revision(active=False, main=f"example.invalid/{REPO}@{UNUSED}")
        reads = []
        result, deletes = run_cleanup(inventories={"revision": [inactive, old_image, active],
                                                   "aci": [{"name": "sample-aci", **template(), "initContainers": None},
                                                           {"name": "sample-empty-init", **template(), "initContainers": []}]},
                                      inventory_reads=reads)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(deletes, [f"{REPO}@{UNUSED}"], result.stdout)
        self.assertEqual(reads, ["apps", "revision", "aci", "jobs"])

    def test_an_image_pinned_by_digest_survives_even_if_the_tag_has_moved(self):
        metadata = [manifest(ACTIVE), manifest(UNUSED, tags=[TAG])]
        for suffix in (f"@{ACTIVE}", f":old-tag@{ACTIVE}", f":{TAG}@{ACTIVE}"):
            with self.subTest(suffix=suffix):
                result, deletes = run_cleanup(metadata=metadata, in_use_by="revision",
                                              reference=f"example.invalid/{REPO}{suffix}")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(deletes, [f"{REPO}@{UNUSED}"], result.stdout)

    def test_external_reference_does_not_require_local_resolution(self):
        for reference in (f"example.invalid/another/app@{INDEX}", f"external.invalid/{REPO}:missing"):
            with self.subTest(reference=reference):
                result, deletes = run_cleanup(in_use_by="revision", reference=reference)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(deletes, [f"{REPO}@{ACTIVE}", f"{REPO}@{UNUSED}"], result.stdout)

    def test_unresolved_in_use_roots_preserve_their_possible_oci_children(self):
        for suffix in (f"@{INDEX}", f":{TAG}", ""):
            with self.subTest(suffix=suffix):
                result, deletes = run_cleanup(
                    metadata=[manifest(ACTIVE), manifest(UNUSED)], bodies={INDEX: index_body(ACTIVE)},
                    in_use_by="revision", reference=f"example.invalid/{REPO}{suffix}",
                )
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertIn("unresolved in-use image refs", result.stderr)
                self.assertEqual(deletes, [], result.stdout)

    def test_extra_repository_checks_its_own_refs_before_deletion(self):
        extra_repo = REPO + "-worker"
        result, deletes = run_cleanup(
            metadata=[manifest(UNUSED)], extra_metadata={extra_repo: [manifest(ACTIVE)]},
            in_use_by="revision", reference=f"example.invalid/{extra_repo}@{INDEX}",
        )
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn(f"unresolved in-use image refs in {extra_repo}", result.stderr)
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
        for invalid in (
            manifest(ACTIVE, updated="unknown"), manifest(UNUSED), {"digest": ACTIVE},
            manifest(ACTIVE, updated="2025-01-00T00:00:00Z"),
            manifest(ACTIVE, updated="2025-02-29T00:00:00Z"),
            manifest(ACTIVE, updated="2025-01-01T00:00:00Zjunk"),
            manifest(ACTIVE, updated="2025-01-01T00:00:00+01:00"),
        ):
            with self.subTest(invalid=invalid):
                result, deletes = run_cleanup(metadata=[manifest(UNUSED), invalid])
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(deletes, [], result.stdout)

    def test_utc_fractional_seconds_preserve_the_full_cutoff(self):
        for timestamp, recent in (
            ("2026-01-02T00:00:00.0000001Z", True),
            ("2026-01-02T00:00:00.5+00:00", True),
            ("2026-01-02T00:00:00.0000000Z", False),
            ("2026-01-01T23:59:59.9999999Z", False),
            ("2024-02-29T00:00:00.1234567Z", False),
        ):
            with self.subTest(timestamp=timestamp):
                result, deletes = run_cleanup(metadata=[manifest(ACTIVE, updated=timestamp)])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(deletes, [] if recent else [f"{REPO}@{ACTIVE}"], result.stdout)

    def test_retains_overridden_images_from_unfinished_job_executions_on_later_pages(self):
        for status in ("Running", "Processing", "Degraded", "Unknown", "NewProviderStatus"):
            for container_template in (template(main=f"example.invalid/{REPO}@{ACTIVE}"),
                                       template(init=f"example.invalid/{REPO}@{ACTIVE}")):
                with self.subTest(status=status, container_template=container_template):
                    calls = []
                    pages = {
                        FIRST_PAGE: {"value": [], "nextLink": SECOND_PAGE},
                        SECOND_PAGE: {"value": [{"properties": {"status": status, "template": container_template}}]},
                    }
                    result, deletes = run_cleanup(in_use_by="job", reference=EXTERNAL_IMAGE, pages=pages, calls=calls)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(deletes, [f"{REPO}@{UNUSED}"], result.stdout)
                    self.assertEqual(calls, [FIRST_PAGE, SECOND_PAGE])

    def test_completed_job_executions_do_not_keep_an_old_image(self):
        executions = [{"properties": {"status": status, "template": template(main=f"example.invalid/{REPO}@{ACTIVE}")}}
                      for status in ("Succeeded", "Failed", "Stopped")]
        result, deletes = run_cleanup(in_use_by="job", reference=EXTERNAL_IMAGE, pages={FIRST_PAGE: {"value": executions}})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(deletes, [f"{REPO}@{ACTIVE}", f"{REPO}@{UNUSED}"], result.stdout)

    def test_missing_and_null_next_link_are_valid_terminal_pages(self):
        execution = {"properties": {"status": "Running", "template": template(main=f"example.invalid/{REPO}@{ACTIVE}")}}
        for terminal in ({"value": [execution]}, {"value": [execution], "nextLink": None}):
            with self.subTest(terminal=terminal):
                result, deletes = run_cleanup(in_use_by="job", reference=EXTERNAL_IMAGE,
                                              pages={FIRST_PAGE: terminal})
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(deletes, [f"{REPO}@{UNUSED}"], result.stdout)

    def test_failed_or_incomplete_job_execution_inventory_stops_deletion(self):
        for response in ({}, {"value": [{"properties": {"status": "Running"}}]},
                         {"value": [{"properties": {"template": template()}}]},
                         {"value": [{"properties": {"status": "Running", "template": template(main=None)}}]},
                         {"value": [], "nextLink": ""},
                         {"value": [], "nextLink": FIRST_PAGE},
                         {"value": [], "nextLink": "https://wrong.example.invalid"},
                         {"value": [], "nextLink": FIRST_PAGE.replace("/example-job/", "/another-job/")},
                         {"value": [], "nextLink": SECOND_PAGE}):
            with self.subTest(response=response):
                result, deletes = run_cleanup(in_use_by="job", reference=EXTERNAL_IMAGE, pages={FIRST_PAGE: response})
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(deletes, [], result.stdout)

        result, deletes = run_cleanup(in_use_by="job", reference=EXTERNAL_IMAGE, fail_at="execution")
        self.assertEqual(result.returncode, 42, result.stderr)
        self.assertEqual(deletes, [], result.stdout)

    def test_job_inventory_permits_empty_group_but_rejects_an_invalid_job(self):
        calls = []
        result, deletes = run_cleanup(jobs=[], calls=calls)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(deletes, [f"{REPO}@{ACTIVE}", f"{REPO}@{UNUSED}"], result.stdout)
        self.assertEqual(calls, [])

        for invalid in ([{}], [{"id": JOB_ID}], [{"id": JOB_ID.replace("rg-fixture", "other-rg"),
                                                 "properties": {"template": template()}}]):
            with self.subTest(invalid=invalid):
                result, deletes = run_cleanup(jobs=invalid, calls=calls)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(deletes, [], result.stdout)
                self.assertEqual(calls, [])

    def test_job_inventory_rejects_null_entries_without_logging_job_variables(self):
        marker = "synthetic-job-variable-must-stay-out-of-logs"
        main = {"name": "main", "image": f"example.invalid/{REPO}@{ACTIVE}",
                "env": [{"name": "SYNTHETIC_VARIABLE", "value": marker}]}
        valid = {"id": JOB_ID, "properties": {"template": {"containers": [main]}}}
        result, deletes = run_cleanup(jobs=[valid])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(deletes, [f"{REPO}@{UNUSED}"], result.stdout)
        self.assertNotIn(marker, result.stdout + result.stderr)

        for invalid in ([valid, None],
                        [{"id": JOB_ID, "properties": {"template": {"containers": [main, None]}}}],
                        [{"id": JOB_ID, "properties": {"template": {"containers": [main], "initContainers": [None]}}}]):
            with self.subTest(invalid=invalid):
                result, deletes = run_cleanup(jobs=invalid)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(deletes, [], result.stdout)
                self.assertNotIn(marker, result.stdout + result.stderr)
