import uuid
from pathlib import Path

from django.conf import settings
from django.core.files import File
from django.core.files.storage import FileSystemStorage
from django.db import models
from django.utils import timezone
from django.utils.text import slugify


def script_upload_path(instance, filename):
    """Build a unique upload path for shared scripts."""
    extension = Path(filename).suffix.lower()
    script_type = getattr(instance, "script_type", "other") or "other"
    base_name = slugify(Path(filename).stem) or "script"
    unique_suffix = uuid.uuid4().hex[:8]
    return f"scripts/{script_type}/{base_name}-{unique_suffix}{extension}"


project_file_storage = FileSystemStorage(
    location=getattr(settings, "PROJECTS_ROOT", settings.MEDIA_ROOT),
    base_url=getattr(settings, "PROJECTS_BASE_URL", "/project-files/"),
)


def project_script_upload_path(instance, filename):
    """Return the project-relative path for a project script."""
    project_slug = instance.project.slug or "project"
    safe_name = Path(filename).name or "script.tf"
    return f"{project_slug}/{safe_name}"


def project_asset_upload_path(instance, filename):
    """Return the project-relative path for a supporting asset."""
    project_slug = instance.project.slug or "project"
    safe_name = Path(filename).name
    return f"{project_slug}/{safe_name}"


class Tag(models.Model):
    name = models.CharField(max_length=50, unique=True)
    color = models.CharField(max_length=7, default="#0d6efd")
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        """Return the tag name for display."""
        return self.name


class Script(models.Model):
    class ScriptType(models.TextChoices):
        ANSIBLE = "ansible", "Ansible"
        TERRAFORM = "terraform", "Terraform"
        OTHER = "other", "Other"

    file = models.FileField(upload_to=script_upload_path)
    description = models.TextField(blank=True)
    tags = models.ManyToManyField(Tag, related_name="scripts", blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="scripts",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)
    original_name = models.CharField(max_length=255)
    script_type = models.CharField(
        max_length=20,
        choices=ScriptType.choices,
        default=ScriptType.OTHER,
    )

    class Meta:
        ordering = ["-uploaded_at"]

    def __str__(self):
        """Return the display filename."""
        return self.filename

    @property
    def filename(self):
        """Return the original filename or stored name."""
        return self.original_name or self.stored_name

    @property
    def stored_name(self):
        """Return the basename of the stored file path."""
        return Path(self.file.name).name


class Project(models.Model):
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="projects",
    )
    name = models.CharField(max_length=150)
    slug = models.SlugField(max_length=180, unique=True, blank=True)
    description = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    allow_all_viewers = models.BooleanField(default=False)
    notify_on_run = models.BooleanField(default=True)

    class Meta:
        ordering = ["-created_at"]
        unique_together = ("owner", "name")

    def __str__(self):
        """Return the project name for display."""
        return self.name

    def save(self, *args, **kwargs):
        """Populate slug and ensure directory before saving."""
        if not self.slug:
            self.slug = self._generate_unique_slug()
        saved = super().save(*args, **kwargs)
        self.ensure_directory()
        return saved

    def _generate_unique_slug(self):
        """Generate a unique slug for the project."""
        base_slug = slugify(self.name) or f"project-{uuid.uuid4().hex[:6]}"
        slug = base_slug
        suffix = 1
        while Project.objects.filter(slug=slug).exclude(pk=self.pk).exists():
            slug = f"{base_slug}-{suffix}"
            suffix += 1
        return slug

    def ensure_directory(self):
        """Create and return the project directory on disk."""
        project_dir = Path(getattr(settings, "PROJECTS_ROOT", settings.MEDIA_ROOT)) / self.slug
        project_dir.mkdir(parents=True, exist_ok=True)
        return project_dir

    def project_directory(self):
        """Return the project directory path."""
        return Path(getattr(settings, "PROJECTS_ROOT", settings.MEDIA_ROOT)) / self.slug

    def next_order_for(self, script_type):
        """Compute the next order value for the given script type."""
        last = (
            self.project_scripts.filter(script_type=script_type)
            .order_by("-order")
            .first()
        )
        return (last.order if last else 0) + 1

    def _ensure_unique_script_name(self, filename):
        """Validate that a script name is unique within the project and storage."""
        clean_name = Path(filename).name
        if not clean_name:
            raise ValueError("Invalid script name.")
        rel_path = f"{self.slug}/{clean_name}"
        if self.project_scripts.filter(file__endswith=f"/{clean_name}").exists():
            raise ValueError(f"A script named '{clean_name}' already exists in this project.")
        if project_file_storage.exists(rel_path):
            raise ValueError(f"A script named '{clean_name}' already exists in storage.")
        return clean_name

    def add_shared_script(self, shared_script, *, added_by=None):
        """Add a shared script to the project pipeline."""
        if shared_script.script_type not in {
            Script.ScriptType.ANSIBLE,
            Script.ScriptType.TERRAFORM,
        }:
            raise ValueError("Only Ansible or Terraform scripts can be added to a project pipeline.")
        original_name = shared_script.original_name or shared_script.filename
        clean_name = self._ensure_unique_script_name(original_name)
        project_script = ProjectScript(
            project=self,
            base_script=shared_script,
            display_name=clean_name,
            description=shared_script.description,
            script_type=shared_script.script_type,
            source=ProjectScript.Source.SHARED,
            order=self.next_order_for(shared_script.script_type),
            added_by=added_by,
        )
        with shared_script.file.open("rb") as source:
            project_script.file.save(clean_name, File(source), save=False)
        project_script.save()
        return project_script

    def add_uploaded_script(self, uploaded_file, *, script_type, description="", added_by=None):
        """Add an uploaded script to the project pipeline."""
        if script_type not in {
            Script.ScriptType.ANSIBLE,
            Script.ScriptType.TERRAFORM,
        }:
            raise ValueError("Only Ansible or Terraform scripts can be uploaded to a project pipeline.")
        clean_name = self._ensure_unique_script_name(uploaded_file.name)
        project_script = ProjectScript(
            project=self,
            display_name=clean_name,
            description=description or "",
            script_type=script_type,
            source=ProjectScript.Source.PROJECT,
            order=self.next_order_for(script_type),
            added_by=added_by,
        )
        project_script.file.save(clean_name, uploaded_file, save=False)
        project_script.save()
        return project_script

    def terraform_scripts(self):
        """Return ordered Terraform scripts for this project."""
        return self.project_scripts.filter(script_type=Script.ScriptType.TERRAFORM).order_by("order", "id")

    def ansible_scripts(self):
        """Return ordered Ansible scripts for this project."""
        return self.project_scripts.filter(script_type=Script.ScriptType.ANSIBLE).order_by("order", "id")

    def has_active_run(self):
        """Check if the project has a pending or running pipeline."""
        return self.runs.filter(
            status__in=[ProjectRun.Status.PENDING, ProjectRun.Status.RUNNING]
        ).exists()

    def add_supporting_file(self, uploaded_file, *, description="", added_by=None):
        """Add a supporting file to the project's storage."""
        directory = self.ensure_directory()
        directory.mkdir(parents=True, exist_ok=True)
        clean_name = Path(uploaded_file.name).name
        if not clean_name:
            raise ValueError("Invalid file name.")
        if self.files.filter(original_name__iexact=clean_name).exists():
            raise ValueError(f"A file named '{clean_name}' already exists in this project.")
        storage_path = f"{self.slug}/{clean_name}"
        if project_file_storage.exists(storage_path):
            raise ValueError(f"A file named '{clean_name}' already exists in storage.")
        project_file = ProjectFile(
            project=self,
            original_name=clean_name,
            description=description or "",
            added_by=added_by,
        )
        project_file.file.save(clean_name, uploaded_file, save=False)
        project_file.save()
        return project_file

    def user_can_view(self, user):
        """Return True if the user can view the project."""
        if not getattr(user, "is_authenticated", False):
            return False
        if user.is_staff or user == self.owner:
            return True
        if self.allow_all_viewers:
            return True
        return self.shared_with.filter(user=user).exists()

    def user_can_manage(self, user):
        """Return True if the user can manage the project."""
        if not getattr(user, "is_authenticated", False):
            return False
        return user.is_staff or user == self.owner

    def user_can_run(self, user):
        """Return True if the user can run pipelines for the project."""
        if not getattr(user, "is_authenticated", False):
            return False
        if user.is_staff or user == self.owner:
            return True
        return self.shared_with.filter(user=user, can_run=True).exists()

    def inventory_script(self):
        """Return the inventory script for this project, if set."""
        return (
            self.project_scripts.filter(
                script_type=Script.ScriptType.ANSIBLE,
                is_inventory=True,
            )
            .select_related("base_script")
            .first()
        )

    def assign_inventory_script(self, project_script):
        """Mark a project script as the inventory script."""
        if project_script.project_id != self.id:
            raise ValueError("Script does not belong to this project.")
        if project_script.script_type != Script.ScriptType.ANSIBLE:
            raise ValueError("Only Ansible scripts can be marked as inventory.")
        ProjectScript.objects.filter(
            project=self,
            script_type=Script.ScriptType.ANSIBLE,
            is_inventory=True,
        ).exclude(pk=project_script.pk).update(is_inventory=False)
        if not project_script.is_inventory:
            project_script.is_inventory = True
            project_script.save(update_fields=["is_inventory"])

    def clear_inventory_script(self):
        """Clear any inventory script for this project."""
        ProjectScript.objects.filter(
            project=self,
            script_type=Script.ScriptType.ANSIBLE,
            is_inventory=True,
        ).update(is_inventory=False)

    def playbook_script(self):
        """Return the playbook script for this project, if set."""
        return (
            self.project_scripts.filter(
                script_type=Script.ScriptType.ANSIBLE,
                is_playbook=True,
            )
            .select_related("base_script")
            .first()
        )

    def assign_playbook_script(self, project_script):
        """Mark a project script as the playbook script."""
        if project_script.project_id != self.id:
            raise ValueError("Script does not belong to this project.")
        if project_script.script_type != Script.ScriptType.ANSIBLE:
            raise ValueError("Only Ansible scripts can be marked as playbooks.")
        ProjectScript.objects.filter(
            project=self,
            script_type=Script.ScriptType.ANSIBLE,
            is_playbook=True,
        ).exclude(pk=project_script.pk).update(is_playbook=False)
        if not project_script.is_playbook:
            project_script.is_playbook = True
            project_script.save(update_fields=["is_playbook"])

    def clear_playbook_script(self):
        """Clear any playbook script for this project."""
        ProjectScript.objects.filter(
            project=self,
            script_type=Script.ScriptType.ANSIBLE,
            is_playbook=True,
        ).update(is_playbook=False)


class ProjectScript(models.Model):
    class Source(models.TextChoices):
        SHARED = "shared", "Shared"
        PROJECT = "project", "Project"

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="project_scripts",
    )
    base_script = models.ForeignKey(
        Script,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="project_instances",
    )
    file = models.FileField(upload_to=project_script_upload_path, storage=project_file_storage)
    display_name = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    script_type = models.CharField(max_length=20, choices=Script.ScriptType.choices)
    order = models.PositiveIntegerField(default=1)
    source = models.CharField(
        max_length=20,
        choices=Source.choices,
        default=Source.PROJECT,
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_project_scripts",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    is_inventory = models.BooleanField(default=False)
    is_playbook = models.BooleanField(default=False)

    class Meta:
        ordering = ["script_type", "order", "id"]

    def __str__(self):
        """Return a readable label for this project script."""
        return f"{self.display_name} ({self.get_script_type_display()})"

    def stage_label(self):
        """Return the script type label for pipeline stages."""
        return self.get_script_type_display()

    def mark_as_inventory(self):
        """Mark this script as the inventory file and clear others."""
        if self.script_type != Script.ScriptType.ANSIBLE:
            raise ValueError("Only Ansible scripts can be used as inventory files.")
        ProjectScript.objects.filter(
            project=self.project,
            script_type=Script.ScriptType.ANSIBLE,
            is_inventory=True,
        ).exclude(pk=self.pk).update(is_inventory=False)
        self.is_inventory = True
        self.save(update_fields=["is_inventory"])

    def clear_inventory(self):
        """Unset the inventory flag for this script."""
        if self.is_inventory:
            self.is_inventory = False
            self.save(update_fields=["is_inventory"])

    def mark_as_playbook(self):
        """Mark this script as the playbook and clear others."""
        if self.script_type != Script.ScriptType.ANSIBLE:
            raise ValueError("Only Ansible scripts can be used as playbooks.")
        ProjectScript.objects.filter(
            project=self.project,
            script_type=Script.ScriptType.ANSIBLE,
            is_playbook=True,
        ).exclude(pk=self.pk).update(is_playbook=False)
        self.is_playbook = True
        self.save(update_fields=["is_playbook"])

    def clear_playbook(self):
        """Unset the playbook flag for this script."""
        if self.is_playbook:
            self.is_playbook = False
            self.save(update_fields=["is_playbook"])


class ProjectRun(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        CANCELED = "canceled", "Canceled"

    class RunType(models.TextChoices):
        APPLY = "apply", "Apply"
        DESTROY = "destroy", "Destroy"

    class PipelineMode(models.TextChoices):
        FULL = "full", "Terraform then Ansible"
        TERRAFORM_ONLY = "terraform", "Terraform only"
        ANSIBLE_ONLY = "ansible", "Ansible only"

    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="runs",
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="project_runs",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    run_type = models.CharField(
        max_length=20,
        choices=RunType.choices,
        default=RunType.APPLY,
    )
    pipeline_mode = models.CharField(
        max_length=20,
        choices=PipelineMode.choices,
        default=PipelineMode.FULL,
    )
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    message = models.TextField(blank=True)
    celery_task_id = models.CharField(max_length=255, blank=True)
    cancel_requested = models.BooleanField(default=False)
    canceled_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        """Return a human-friendly label for the run."""
        return f"Run #{self.pk} for {self.project.name}"


class ProjectRunStep(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        RUNNING = "running", "Running"
        SUCCEEDED = "succeeded", "Succeeded"
        FAILED = "failed", "Failed"
        CANCELED = "canceled", "Canceled"

    run = models.ForeignKey(
        ProjectRun,
        on_delete=models.CASCADE,
        related_name="steps",
    )
    project_script = models.ForeignKey(
        ProjectScript,
        on_delete=models.CASCADE,
        related_name="run_steps",
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )
    order = models.PositiveIntegerField(default=1)
    output = models.TextField(blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["order", "id"]

    def __str__(self):
        """Return a human-friendly label for the run step."""
        return f"{self.project_script.display_name} ({self.get_status_display()})"


class ProjectFile(models.Model):
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="files",
    )
    file = models.FileField(upload_to=project_asset_upload_path, storage=project_file_storage)
    original_name = models.CharField(max_length=255)
    description = models.CharField(max_length=255, blank=True)
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="uploaded_project_files",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-uploaded_at"]

    def __str__(self):
        """Return the original filename for display."""
        return self.original_name


class ProjectShare(models.Model):
    project = models.ForeignKey(
        Project,
        on_delete=models.CASCADE,
        related_name="shared_with",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="shared_projects",
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="project_shares_created",
    )
    can_run = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = ("project", "user")
        ordering = ["user__username"]

    def __str__(self):
        """Return a label describing the share relationship."""
        return f"{self.user} -> {self.project}"
