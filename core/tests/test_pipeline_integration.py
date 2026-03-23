import os
import time
import shutil
from pathlib import Path
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TransactionTestCase
from django.urls import reverse

from core.models import Project, ProjectRun, Script


@skipUnless(
    os.environ.get("RUN_PIPELINE_INTEGRATION") == "1",
    "Set RUN_PIPELINE_INTEGRATION=1 to enable full pipeline integration test.",
)
class PipelineIntegrationTest(TransactionTestCase):
    """Exercise the full pipeline via HTTP + Celery + Terraform/Ansible."""

    reset_sequences = True

    def setUp(self):
        if shutil.which("terraform") is None:
            self.skipTest("terraform executable not found on PATH.")
        if shutil.which("ansible-playbook") is None:
            self.skipTest("ansible-playbook executable not found on PATH.")

        username = f"pipeline_tester_{int(time.time())}"
        self.user = get_user_model().objects.create_user(
            username=username,
            email=f"{username}@example.com",
            password="test-pass-1234",
        )
        logged_in = self.client.login(username=username, password="test-pass-1234")
        self.assertTrue(logged_in)

        self.project = self._create_project()
        slug_path = os.environ.get("INTEGRATION_PROJECT_SLUG_PATH", "").strip()
        if slug_path:
            try:
                Path(slug_path).write_text(self.project.slug, encoding="utf-8")
            except OSError:
                pass

    def test_full_pipeline_succeeds(self):
        terraform_files = self._load_fixture_files("terraform", allowed_exts={".tf", ".tfvars"})
        ansible_files = self._load_fixture_files("ansible", allowed_exts={".yml", ".yaml", ".ini", ".cfg"})

        self._upload_scripts(script_type=Script.ScriptType.TERRAFORM, prefix="tf_upload", files=terraform_files)
        self._upload_scripts(script_type=Script.ScriptType.ANSIBLE, prefix="ans_upload", files=ansible_files)
        self._set_playbook()
        self._assert_project_directory_contains(terraform_files, label="Terraform")
        self._assert_project_directory_contains(ansible_files, label="Ansible")

        apply_run = self._start_run("project_run", pipeline_mode=ProjectRun.PipelineMode.FULL)
        apply_duration = self._duration_seconds(apply_run)
        if apply_duration is not None:
            print(f"Deployment duration (s): {apply_duration:.2f}")

        destroy_run = self._start_run("project_destroy")
        destroy_duration = self._duration_seconds(destroy_run)
        if destroy_duration is not None:
            print(f"Teardown duration (s): {destroy_duration:.2f}")

        self._write_timings(
            deployment_seconds=apply_duration,
            teardown_seconds=destroy_duration,
            deployment_run_id=apply_run.pk,
            teardown_run_id=destroy_run.pk,
        )

    def _start_run(self, route_name, *, pipeline_mode=None):
        run_url = reverse(route_name, kwargs={"slug": self.project.slug})
        payload = {}
        if pipeline_mode is not None:
            payload["pipeline_mode"] = pipeline_mode

        existing_run_ids = set(self.project.runs.values_list("pk", flat=True))
        start = time.monotonic()
        response = self.client.post(run_url, data=payload, follow=True)
        self.assertEqual(response.status_code, 200)

        run = self._wait_for_new_run(existing_run_ids, start)
        run = self._wait_for_specific_run_completion(run.pk, start)
        self.assertEqual(
            run.status,
            ProjectRun.Status.SUCCEEDED,
            msg=f"Run #{run.pk} failed with status {run.status}: {run.message}",
        )
        return run

    def _duration_seconds(self, run):
        if run.started_at and run.finished_at:
            return (run.finished_at - run.started_at).total_seconds()
        return None

    def _write_timings(self, **values):
        output_path = os.environ.get("INTEGRATION_TIMINGS_PATH", "").strip()
        if not output_path:
            return

        content = []
        for key, value in values.items():
            if isinstance(value, float):
                content.append(f"{key}={value:.2f}")
            elif value is None:
                content.append(f"{key}=")
            else:
                content.append(f"{key}={value}")
        try:
            Path(output_path).write_text("\n".join(content) + "\n", encoding="utf-8")
        except OSError:
            self.fail(f"Unable to write timings file: {output_path}")

    def _assert_project_directory_contains(self, uploaded_files, *, label):
        expected_names = sorted(file_obj.name for file_obj in uploaded_files)
        project_dir = self.project.project_directory()
        actual_names = sorted(path.name for path in project_dir.iterdir() if path.is_file())
        missing = [name for name in expected_names if name not in actual_names]
        self.assertFalse(
            missing,
            msg=(
                f"{label} upload did not reach project directory {project_dir}. "
                f"Missing: {missing}. Present: {actual_names}"
            ),
        )

    def _create_project(self):
        name = f"Integration Test {int(time.time())}"
        response = self.client.post(
            reverse("project_list"),
            data={"name": name, "description": "Integration test project"},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)
        return Project.objects.get(name=name)

    def _upload_scripts(self, *, script_type, prefix, files):
        detail_url = reverse("project_detail", kwargs={"slug": self.project.slug})
        data = {
            "action": "upload",
            "script_type": script_type,
            f"{prefix}-description": "Integration test upload",
            f"{prefix}-files": files,
        }
        response = self.client.post(detail_url, data=data, follow=True)
        self.assertEqual(response.status_code, 200)

    def _set_playbook(self):
        playbook_name = os.environ.get("ANSIBLE_PLAYBOOK_FILE", "").strip()
        ansible_qs = self.project.project_scripts.filter(script_type=Script.ScriptType.ANSIBLE)
        if playbook_name:
            playbook = ansible_qs.filter(display_name=playbook_name).first()
            if playbook is None:
                self.fail(f"ANSIBLE_PLAYBOOK_FILE '{playbook_name}' was not uploaded.")
        else:
            playbook = ansible_qs.filter(display_name__iendswith=(".yml", ".yaml")).first()
            if playbook is None:
                self.fail("No Ansible playbook (.yml/.yaml) found to set as playbook.")

        detail_url = reverse("project_detail", kwargs={"slug": self.project.slug})
        response = self.client.post(
            detail_url,
            data={"action": "set-playbook", "playbook_script": playbook.pk},
            follow=True,
        )
        self.assertEqual(response.status_code, 200)

    def _wait_for_run_completion(self, start_time):
        timeout = int(os.environ.get("PIPELINE_TIMEOUT_SECONDS", "1800"))
        poll_interval = int(os.environ.get("PIPELINE_POLL_SECONDS", "5"))
        run = None
        while time.monotonic() - start_time < timeout:
            run = ProjectRun.objects.filter(project=self.project).order_by("-created_at").first()
            if run and run.status in {
                ProjectRun.Status.SUCCEEDED,
                ProjectRun.Status.FAILED,
                ProjectRun.Status.CANCELED,
            }:
                return run
            time.sleep(poll_interval)
        self.fail(f"Pipeline did not finish within {timeout} seconds.")

    def _wait_for_new_run(self, existing_run_ids, start_time):
        timeout = int(os.environ.get("PIPELINE_TIMEOUT_SECONDS", "1800"))
        poll_interval = int(os.environ.get("PIPELINE_POLL_SECONDS", "5"))
        while time.monotonic() - start_time < timeout:
            run = (
                ProjectRun.objects.filter(project=self.project)
                .exclude(pk__in=existing_run_ids)
                .order_by("-created_at")
                .first()
            )
            if run is not None:
                return run
            time.sleep(poll_interval)
        self.fail(f"No run was created within {timeout} seconds.")

    def _wait_for_specific_run_completion(self, run_id, start_time):
        timeout = int(os.environ.get("PIPELINE_TIMEOUT_SECONDS", "1800"))
        poll_interval = int(os.environ.get("PIPELINE_POLL_SECONDS", "5"))
        while time.monotonic() - start_time < timeout:
            run = ProjectRun.objects.get(pk=run_id)
            if run.status in {
                ProjectRun.Status.SUCCEEDED,
                ProjectRun.Status.FAILED,
                ProjectRun.Status.CANCELED,
            }:
                return run
            time.sleep(poll_interval)
        self.fail(f"Run #{run_id} did not finish within {timeout} seconds.")

    def _load_fixture_files(self, subdir, *, allowed_exts):
        fixtures_dir = Path(__file__).resolve().parent / "fixtures" / subdir
        if not fixtures_dir.exists():
            self.fail(f"Missing fixtures directory: {fixtures_dir}")
        files = []
        for path in sorted(fixtures_dir.iterdir()):
            if path.is_file() and path.suffix.lower() in allowed_exts:
                files.append(self._load_file(path))
        if not files:
            self.fail(f"No fixture files found in {fixtures_dir}")
        return files

    def _load_file(self, path):
        with path.open("rb") as handle:
            content = handle.read()
        return SimpleUploadedFile(path.name, content)
