import logging
import shutil
import subprocess
import time
from pathlib import Path

from billiard.exceptions import SoftTimeLimitExceeded
from celery import shared_task
from django.utils import timezone
from django.conf import settings
from django.core.mail import send_mail
from django.db import OperationalError

from .models import ProjectRun, ProjectRunStep, Script

RETRYABLE_EXCEPTIONS = (
    OperationalError,
    ConnectionError,
    TimeoutError,
    SoftTimeLimitExceeded,
)

@shared_task(
    bind=True,
    autoretry_for=RETRYABLE_EXCEPTIONS,
    retry_backoff=True,
    retry_jitter=True,
    retry_kwargs={"max_retries": 3},
)
def simulate_long_running_job(self, duration=5):
    """
    Simple Celery task for manual testing.
    Sleeps for `duration` seconds and returns a message.
    """
    for second in range(duration):
        # Update task state so progress is visible in the worker logs/results table.
        self.update_state(state="PROGRESS", meta={"second": second + 1})
        time.sleep(1)
    return f"Completed after {duration} seconds"


@shared_task(
    bind=True,
    autoretry_for=RETRYABLE_EXCEPTIONS,
    retry_backoff=True,
    retry_jitter=True,
    retry_kwargs={"max_retries": 3},
    soft_time_limit=3600,
    time_limit=3900,
)
def run_project_pipeline(self, project_run_id):
    """Execute the project pipeline for the given run id."""
    try:
        run = ProjectRun.objects.select_related("project").get(pk=project_run_id)
    except ProjectRun.DoesNotExist:
        return "Project run was not found."

    if run.status == ProjectRun.Status.CANCELED or run.cancel_requested:
        run.status = ProjectRun.Status.CANCELED
        run.message = "Run canceled before start."
        run.finished_at = timezone.now()
        run.canceled_at = run.finished_at
        run.save(update_fields=["status", "message", "finished_at", "canceled_at", "updated_at"])
        return run.message

    if run.status != ProjectRun.Status.PENDING:
        return f"Run is already {run.get_status_display()}."

    run.status = ProjectRun.Status.RUNNING
    run.started_at = timezone.now()
    run.message = "Pipeline execution started."
    run.save(update_fields=["status", "started_at", "message", "updated_at"])

    if _cancel_if_requested(run, "Run canceled before starting pipeline."):
        return run.message

    terraform_scripts = list(run.project.terraform_scripts())
    playbook_script = run.project.playbook_script()
    pipeline_mode = run.pipeline_mode or ProjectRun.PipelineMode.FULL

    wants_terraform = run.run_type == ProjectRun.RunType.DESTROY or pipeline_mode in {
        ProjectRun.PipelineMode.FULL,
        ProjectRun.PipelineMode.TERRAFORM_ONLY,
    }
    enforce_terraform = run.run_type == ProjectRun.RunType.DESTROY or pipeline_mode == ProjectRun.PipelineMode.TERRAFORM_ONLY
    wants_ansible = run.run_type == ProjectRun.RunType.APPLY and pipeline_mode in {
        ProjectRun.PipelineMode.FULL,
        ProjectRun.PipelineMode.ANSIBLE_ONLY,
    }
    enforce_ansible = run.run_type == ProjectRun.RunType.APPLY and pipeline_mode == ProjectRun.PipelineMode.ANSIBLE_ONLY

    if run.run_type == ProjectRun.RunType.DESTROY and not terraform_scripts:
        run.status = ProjectRun.Status.FAILED
        run.message = "Cannot destroy infrastructure because no Terraform scripts are associated with this project."
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "message", "finished_at", "updated_at"])
        _notify_run_completion(run)
        return run.message

    if run.run_type == ProjectRun.RunType.APPLY and not terraform_scripts and not playbook_script:
        run.status = ProjectRun.Status.FAILED
        run.message = "No scripts are configured for this project."
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "message", "finished_at", "updated_at"])
        _notify_run_completion(run)
        return "No scripts configured."

    if enforce_terraform and not terraform_scripts:
        run.status = ProjectRun.Status.FAILED
        run.message = "Pipeline is configured to run Terraform, but no Terraform scripts are available."
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "message", "finished_at", "updated_at"])
        _notify_run_completion(run)
        return run.message

    if enforce_ansible and not playbook_script:
        run.status = ProjectRun.Status.FAILED
        run.message = "Pipeline is configured to run Ansible, but no playbook is selected."
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "message", "finished_at", "updated_at"])
        _notify_run_completion(run)
        return run.message

    order_counter = 1
    terraform_completed = False

    if wants_terraform and terraform_scripts:
        if _cancel_if_requested(run, "Run canceled before Terraform stage."):
            return run.message
        primary_script = terraform_scripts[0]
        step = ProjectRunStep.objects.create(
            run=run,
            project_script=primary_script,
            status=ProjectRunStep.Status.RUNNING,
            started_at=timezone.now(),
            order=order_counter,
        )
        try:
            mode = "destroy" if run.run_type == ProjectRun.RunType.DESTROY else "apply"
            output = _execute_terraform_stage(run.project, mode=mode)
        except Exception as exc:  # noqa: BLE001 - want the raw exception for logging
            if isinstance(exc, RETRYABLE_EXCEPTIONS):
                raise
            step.status = ProjectRunStep.Status.FAILED
            step.output = f"Pipeline halted.\n{exc}"
            step.finished_at = timezone.now()
            step.save(update_fields=["status", "output", "finished_at"])
            run.status = ProjectRun.Status.FAILED
            run.message = f"Terraform stage failed: {exc}"
            run.finished_at = timezone.now()
            run.save(update_fields=["status", "message", "finished_at", "updated_at"])
            _notify_run_completion(run)

            for remaining_script in terraform_scripts[1:]:
                order_counter += 1
                ProjectRunStep.objects.create(
                    run=run,
                    project_script=remaining_script,
                    status=ProjectRunStep.Status.FAILED,
                    order=order_counter,
                    output="Terraform stage failed before this file could be applied.",
                    started_at=timezone.now(),
                    finished_at=timezone.now(),
                )
            return run.message

        if _cancel_if_requested(run, "Run canceled during Terraform stage."):
            step.status = ProjectRunStep.Status.CANCELED
            step.output = "Canceled by user."
            step.finished_at = timezone.now()
            step.save(update_fields=["status", "output", "finished_at"])
            return run.message

        step.status = ProjectRunStep.Status.SUCCEEDED
        step.output = output or "Completed successfully."
        step.finished_at = timezone.now()
        step.save(update_fields=["status", "output", "finished_at"])
        order_counter += 1
        terraform_completed = True

        for additional_script in terraform_scripts[1:]:
            ProjectRunStep.objects.create(
                run=run,
                project_script=additional_script,
                status=ProjectRunStep.Status.SUCCEEDED,
                order=order_counter,
                output="Executed as part of the Terraform stage.",
                started_at=timezone.now(),
                finished_at=timezone.now(),
            )
            order_counter += 1

    if run.run_type == ProjectRun.RunType.DESTROY:
        if _cancel_if_requested(run, "Run canceled before destroy completion."):
            return run.message
        run.status = ProjectRun.Status.SUCCEEDED
        run.message = "Terraform destroy completed successfully."
        run.finished_at = timezone.now()
        run.save(update_fields=["status", "message", "finished_at", "updated_at"])
        _notify_run_completion(run)
        return run.message

    if terraform_completed and run.run_type == ProjectRun.RunType.APPLY and wants_ansible:
        # Allow infrastructure to settle before running Ansible.
        run.message = "Terraform completed. Waiting 15 seconds before Ansible stage."
        run.save(update_fields=["message", "updated_at"])
        time.sleep(15)

    if run.run_type == ProjectRun.RunType.APPLY and wants_ansible:
        if _cancel_if_requested(run, "Run canceled before Ansible stage."):
            return run.message
        if not playbook_script:
            if enforce_ansible:
                run.status = ProjectRun.Status.FAILED
                run.message = "Pipeline is configured to run Ansible, but no playbook is selected."
                run.finished_at = timezone.now()
                run.save(update_fields=["status", "message", "finished_at", "updated_at"])
                _notify_run_completion(run)
                return run.message
        if playbook_script:
            step = ProjectRunStep.objects.create(
                run=run,
                project_script=playbook_script,
                status=ProjectRunStep.Status.RUNNING,
                started_at=timezone.now(),
                order=order_counter,
            )
            try:
                output = _execute_ansible_playbook(run.project, playbook_script)
            except Exception as exc:
                if isinstance(exc, RETRYABLE_EXCEPTIONS):
                    raise
                step.status = ProjectRunStep.Status.FAILED
                step.output = f"Pipeline halted.\n{exc}"
                step.finished_at = timezone.now()
                step.save(update_fields=["status", "output", "finished_at"])
                run.status = ProjectRun.Status.FAILED
                run.message = f"Failed running playbook '{playbook_script.display_name}': {exc}"
                run.finished_at = timezone.now()
                run.save(update_fields=["status", "message", "finished_at", "updated_at"])
                _notify_run_completion(run)
                return run.message

            if _cancel_if_requested(run, "Run canceled during Ansible stage."):
                step.status = ProjectRunStep.Status.CANCELED
                step.output = "Canceled by user."
                step.finished_at = timezone.now()
                step.save(update_fields=["status", "output", "finished_at"])
                return run.message

            step.status = ProjectRunStep.Status.SUCCEEDED
            step.output = output or "Ansible playbook completed successfully."
            step.finished_at = timezone.now()
            step.save(update_fields=["status", "output", "finished_at"])
            order_counter += 1

    if _cancel_if_requested(run, "Run canceled before completion."):
        return run.message

    run.status = ProjectRun.Status.SUCCEEDED
    run.message = "Pipeline completed successfully."
    run.finished_at = timezone.now()
    run.save(update_fields=["status", "message", "finished_at", "updated_at"])
    _notify_run_completion(run)
    return run.message


def _cancel_if_requested(run, message):
    """Return True if cancel was requested and the run was marked as canceled."""
    run.refresh_from_db(fields=["status", "cancel_requested"])
    if run.status == ProjectRun.Status.CANCELED or run.cancel_requested:
        run.status = ProjectRun.Status.CANCELED
        run.message = message
        run.finished_at = timezone.now()
        run.canceled_at = run.finished_at
        run.save(update_fields=["status", "message", "finished_at", "canceled_at", "updated_at"])
        return True
    return False


def _notify_run_completion(run):
    """Email run completion status to run-enabled users."""
    project = run.project
    if not getattr(project, "notify_on_run", False):
        return

    recipients = {project.owner.email} if project.owner.email else set()
    run_user_emails = project.shared_with.filter(
        can_run=True,
        user__email__isnull=False,
    ).exclude(user__email="").values_list("user__email", flat=True)
    recipients.update(run_user_emails)
    if not recipients:
        return

    status_label = run.get_status_display()
    started = run.started_at.strftime("%Y-%m-%d %H:%M:%S") if run.started_at else "—"
    finished = run.finished_at.strftime("%Y-%m-%d %H:%M:%S") if run.finished_at else "—"
    subject = f"[ARES] {project.name} run #{run.pk} {status_label.lower()}"
    body = (
        f"Project: {project.name}\n"
        f"Run ID: {run.pk}\n"
        f"Status: {status_label}\n"
        f"Run type: {run.get_run_type_display()}\n"
        f"Pipeline mode: {run.get_pipeline_mode_display()}\n"
        f"Started: {started}\n"
        f"Finished: {finished}\n"
    )
    try:
        send_mail(
            subject,
            body,
            getattr(settings, "DEFAULT_FROM_EMAIL", None),
            list(recipients),
            fail_silently=False,
        )
    except Exception:
        logging.exception("Failed to send run completion email.")


def _execute_ansible_playbook(project, playbook_script):
    """Run ansible-playbook for the selected playbook script."""
    if shutil.which("ansible-playbook") is None:
        raise RuntimeError("ansible-playbook executable not found. Please install Ansible and ensure it is on PATH.")

    workdir = project.project_directory()
    playbook_name = Path(playbook_script.file.path).name
    command = ["ansible-playbook", playbook_name]
    return _run_command(command, cwd=workdir)


def _execute_terraform_stage(project, mode="apply") -> str:
    """Run the Terraform stage for a project and return combined logs."""
    workdir = project.project_directory()
    if shutil.which("terraform") is None:
        raise RuntimeError("Terraform executable not found. Please install Terraform and ensure it is on PATH.")

    terraform_commands = [
        ["terraform", "init", "-input=false"],
        ["terraform", "validate"],
    ]
    if mode == "destroy":
        terraform_commands.append(["terraform", "destroy", "-auto-approve", "-input=false"])
    else:
        terraform_commands.extend(
            [
                ["terraform", "plan", "-input=false"],
                ["terraform", "apply", "-auto-approve", "-input=false"],
            ]
        )

    logs = []
    for cmd in terraform_commands:
        logs.append(_run_command(cmd, cwd=workdir))
    return "\n\n".join(logs)


def run_terraform_destroy_now(project):
    """Run terraform destroy immediately for a project."""
    return _execute_terraform_stage(project, mode="destroy")


def _run_command(cmd, *, cwd: Path) -> str:
    """Run a command and return combined stdout/stderr output."""
    pretty_cmd = " ".join(cmd)
    process = subprocess.run(
        cmd,
        cwd=str(cwd),
        capture_output=True,
        text=True,
        check=False,
    )
    stdout = process.stdout or ""
    stderr = process.stderr or ""
    combined = f"$ {pretty_cmd}\n{stdout}{stderr}"
    if process.returncode != 0:
        raise RuntimeError(combined or f"Command `{pretty_cmd}` exited with {process.returncode}")
    return combined
