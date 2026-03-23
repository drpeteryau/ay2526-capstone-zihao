import shutil
from pathlib import Path
from datetime import timedelta

from django.contrib import messages
from django.contrib.auth import login as auth_login, logout as auth_logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme

from .forms import (
    ProjectDeleteForm,
    ProjectFileUploadForm,
    ProjectForm,
    ProjectScriptSelectionForm,
    ProjectScriptUploadForm,
    ProjectShareForm,
    ProjectVisibilityForm,
    RegistrationForm,
    ScriptDeleteForm,
    ScriptUploadForm,
    TagDeleteForm,
    TagForm,
)
from .models import (
    Project,
    ProjectFile,
    ProjectRun,
    ProjectRunStep,
    ProjectScript,
    ProjectShare,
    Script,
    Tag,
    project_file_storage,
)
from ares.celery import app as celery_app
from .tasks import run_project_pipeline, run_terraform_destroy_now


def _querystring_without(request, exclude=None):
    """Return the current querystring without the specified keys."""
    params = request.GET.copy()
    for key in set(exclude or []):
        if key in params:
            params.pop(key)
    return params.urlencode()


def _filter_tags_queryset(request):
    """Filter tags based on the search query."""
    query = request.GET.get("q", "").strip()
    tags_qs = Tag.objects.all()
    if query:
        tags_qs = tags_qs.filter(
            Q(name__icontains=query) | Q(description__icontains=query)
        )
    return tags_qs, query


def _collect_project_artifacts(project):
    """Return disk files in the project directory not tracked as scripts/files."""
    project_dir = project.project_directory()
    if not project_dir.exists():
        return []
    known_files = set()
    for script in project.project_scripts.only("file"):
        if script.file and script.file.name:
            known_files.add(Path(script.file.name))
    for uploaded in project.files.only("file"):
        if uploaded.file and uploaded.file.name:
            known_files.add(Path(uploaded.file.name))

    ignored_dirs = {".terraform", ".git", "__pycache__", ".venv", "venv", "node_modules"}
    artifacts = []
    for path in project_dir.rglob("*"):
        if not path.is_file():
            continue
        rel_path = path.relative_to(project_dir)
        if any(part in ignored_dirs for part in rel_path.parts):
            continue
        storage_rel = Path(project.slug) / rel_path
        if storage_rel in known_files:
            continue
        try:
            stat = path.stat()
        except OSError:
            continue
        artifacts.append(
            {
                "name": path.name,
                "rel_path": str(rel_path),
                "size": stat.st_size,
                "modified": timezone.datetime.fromtimestamp(
                    stat.st_mtime,
                    tz=timezone.get_current_timezone(),
                ),
                "url": project_file_storage.url(str(storage_rel)),
            }
        )
    artifacts.sort(key=lambda item: item["rel_path"].lower())
    return artifacts


def _build_tag_context(
    request,
    *,
    create_form=None,
    edit_form=None,
    delete_form=None,
    edit_target=None,
    delete_target=None,
    open_modal=None,
):
    """Build context for the tag list view with optional modal state."""
    tags_qs, query = _filter_tags_queryset(request)
    paginator = Paginator(tags_qs, 10)
    page_obj = paginator.get_page(request.GET.get("page"))

    create_form = create_form or TagForm()
    edit_form = edit_form or TagForm()
    delete_form = delete_form or TagDeleteForm()

    context = {
        "tags": page_obj,
        "page_obj": page_obj,
        "paginator": paginator,
        "is_paginated": page_obj.has_other_pages(),
        "query": query,
        "query_string": _querystring_without(request, exclude=["page"]),
        "create_form": create_form,
        "edit_form": edit_form,
        "delete_form": delete_form,
        "edit_target": edit_target,
        "delete_target": delete_target,
        "open_modal": open_modal,
        "can_delete_tags": request.user.is_staff,
        "total_count": paginator.count,
    }
    context.setdefault("edit_action", "")
    context.setdefault("delete_action", "")
    return context


def _clean_int_list(values):
    """Convert list values to ints, ignoring invalid entries."""
    cleaned = []
    for value in values:
        try:
            cleaned.append(int(value))
        except (TypeError, ValueError):
            continue
    return cleaned


def _filter_scripts_queryset(request):
    """Filter scripts based on query string parameters."""
    query = request.GET.get("q", "").strip()
    raw_type = request.GET.get("type", "").strip().lower()
    selected_type = raw_type if raw_type in Script.ScriptType.values else ""

    tag_ids = _clean_int_list(request.GET.getlist("tag"))

    scripts_qs = Script.objects.select_related("uploaded_by").prefetch_related("tags").all()

    if query:
        scripts_qs = scripts_qs.filter(
            Q(original_name__icontains=query)
            | Q(description__icontains=query)
            | Q(tags__name__icontains=query)
            | Q(script_type__icontains=query)
        ).distinct()

    if selected_type:
        scripts_qs = scripts_qs.filter(script_type=selected_type)

    if tag_ids:
        scripts_qs = scripts_qs.filter(tags__id__in=tag_ids).distinct()

    return scripts_qs, query, selected_type, tag_ids


def _build_script_context(
    request,
    *,
    upload_form=None,
    delete_form=None,
    delete_target=None,
    open_modal=None,
):
    """Build context for the script list view with optional modal state."""
    scripts_qs, query, selected_type, selected_tags = _filter_scripts_queryset(request)
    paginator = Paginator(scripts_qs, 10)
    page_obj = paginator.get_page(request.GET.get("page"))

    upload_form = upload_form or ScriptUploadForm()
    delete_form = delete_form or ScriptDeleteForm()

    context = {
        "scripts": page_obj,
        "page_obj": page_obj,
        "paginator": paginator,
        "is_paginated": page_obj.has_other_pages(),
        "query": query,
        "query_string": _querystring_without(request, exclude=["page"]),
        "upload_form": upload_form,
        "delete_form": delete_form,
        "delete_target": delete_target,
        "open_modal": open_modal,
        "selected_type": selected_type,
        "selected_tags": selected_tags,
        "available_tags": Tag.objects.order_by("name"),
        "total_count": paginator.count,
    }
    context.setdefault("delete_target", None)
    return context


def _add_form_control_classes(form):
    """Ensure form fields have the form-control CSS class."""
    for field in form.fields.values():
        existing = field.widget.attrs.get("class", "")
        classes = existing.split()
        if "form-control" not in classes:
            classes.append("form-control")
        field.widget.attrs["class"] = " ".join(classes)


def _projects_user_can_view(user):
    """Return a queryset of projects visible to the given user."""
    if not getattr(user, "is_authenticated", False):
        return Project.objects.none()
    if user.is_staff:
        return Project.objects.all()
    return Project.objects.filter(
        Q(owner=user) | Q(allow_all_viewers=True) | Q(shared_with__user=user)
    ).distinct()


def _overview_metrics(user):
    """Compute overview metrics and accessible projects for a user."""
    now = timezone.now()
    day_ago = now - timedelta(days=1)
    active_statuses = [ProjectRun.Status.PENDING, ProjectRun.Status.RUNNING]

    accessible_projects = _projects_user_can_view(user)

    metrics = {
        "projects_total": Project.objects.count(),
        "projects_accessible": accessible_projects.count(),
        "projects_owned": Project.objects.filter(owner=user).count()
        if getattr(user, "is_authenticated", False)
        else 0,
        "projects_shared": ProjectShare.objects.filter(user=user).count()
        if getattr(user, "is_authenticated", False)
        else 0,
        "scripts_total": Script.objects.count(),
        "scripts_ansible": Script.objects.filter(script_type=Script.ScriptType.ANSIBLE).count(),
        "scripts_terraform": Script.objects.filter(script_type=Script.ScriptType.TERRAFORM).count(),
        "tags_total": Tag.objects.count(),
        "runs_total": ProjectRun.objects.count(),
        "runs_last_24h": ProjectRun.objects.filter(created_at__gte=day_ago).count(),
        "runs_failed_24h": ProjectRun.objects.filter(
            status=ProjectRun.Status.FAILED, created_at__gte=day_ago
        ).count(),
        "runs_active": ProjectRun.objects.filter(status__in=active_statuses).count(),
    }
    return metrics, accessible_projects


def home_overview(request):
    """Render the public home overview page."""
    metrics, accessible_projects = _overview_metrics(request.user)
    recent_runs = (
        ProjectRun.objects.select_related("project", "requested_by")
        .filter(project__in=accessible_projects)
        .order_by("-created_at")[:5]
        if accessible_projects.exists()
        else ProjectRun.objects.none()
    )
    context = {
        "metrics": metrics,
        "recent_runs": recent_runs,
    }
    return render(request, "home.html", context)


@login_required
def dashboard(request):
    """Render the authenticated dashboard page."""
    metrics, accessible_projects = _overview_metrics(request.user)
    recent_runs = (
        ProjectRun.objects.select_related("project", "requested_by")
        .filter(project__in=accessible_projects)
        .order_by("-created_at")[:5]
    )
    context = {
        "metrics": metrics,
        "recent_runs": recent_runs,
    }
    return render(request, "dashboard.html", context)


def login_view(request):
    """Handle user login and redirect safely."""
    redirect_to = request.POST.get("next") or request.GET.get("next")
    if redirect_to and not url_has_allowed_host_and_scheme(
        redirect_to,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        redirect_to = None

    if request.method == "POST":
        form = AuthenticationForm(request, data=request.POST)
        _add_form_control_classes(form)
        if form.is_valid():
            auth_login(request, form.get_user())
            messages.success(request, "Welcome back!")
            return redirect(redirect_to or "dashboard")
    else:
        form = AuthenticationForm(request)
        _add_form_control_classes(form)
    return render(request, "auth/login.html", {"form": form, "next": redirect_to})


def register(request):
    """Handle user registration."""
    if request.method == "POST":
        form = RegistrationForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Account created. Please log in.")
            return redirect("login")
    else:
        form = RegistrationForm()
    return render(request, "auth/register.html", {"form": form})


def logout_view(request):
    """Log the user out and redirect to the appropriate page."""
    if request.method == "POST":
        auth_logout(request)
        messages.info(request, "You have been signed out.")
        return redirect("hello")
    return redirect("dashboard")


@login_required
def tag_list(request):
    """Render the tag list view."""
    context = _build_tag_context(request)
    return render(request, "tags/list.html", context)


@login_required
def tag_create(request):
    """Create a new tag from posted form data."""
    if request.method != "POST":
        return redirect("tag_list")
    form = TagForm(request.POST)
    if form.is_valid():
        form.save()
        messages.success(request, "Tag created successfully.")
        return redirect("tag_list")

    context = _build_tag_context(request, create_form=form, open_modal="create")
    return render(request, "tags/list.html", context, status=400)


@login_required
def tag_update(request, pk):
    """Update an existing tag."""
    tag = get_object_or_404(Tag, pk=pk)
    if request.method != "POST":
        return redirect("tag_list")
    form = TagForm(request.POST, instance=tag)
    if form.is_valid():
        form.save()
        messages.success(request, f"Tag '{tag.name}' updated successfully.")
        return redirect("tag_list")

    context = _build_tag_context(
        request,
        edit_form=form,
        edit_target=tag,
        open_modal="edit",
    )
    context["edit_action"] = reverse("tag_update", args=[tag.pk])
    return render(request, "tags/list.html", context, status=400)


@login_required
def tag_delete(request, pk):
    """Delete a tag if the user has permission."""
    tag = get_object_or_404(Tag, pk=pk)
    if not request.user.is_staff:
        messages.error(request, "You do not have permission to delete tags.")
        return redirect("tag_list")
    if request.method != "POST":
        return redirect("tag_list")
    form = TagDeleteForm(request.POST, expected=tag.name)
    if form.is_valid():
        tag_name = tag.name
        tag.delete()
        messages.success(request, f"Tag '{tag_name}' deleted.")
        return redirect("tag_list")

    context = _build_tag_context(
        request,
        delete_form=form,
        delete_target=tag,
        open_modal="delete",
    )
    context["delete_action"] = reverse("tag_delete", args=[tag.pk])
    return render(request, "tags/list.html", context, status=400)


@login_required
def script_list(request):
    """Render the script list view."""
    context = _build_script_context(request)
    return render(request, "scripts/list.html", context)


@login_required
def script_upload(request):
    """Upload one or more scripts to the shared library."""
    if request.method != "POST":
        return redirect("script_list")
    form = ScriptUploadForm(request.POST, request.FILES)
    if form.is_valid():
        tags = list(form.cleaned_data.get("tags", []))
        description = form.cleaned_data.get("description", "")
        files = form.cleaned_data.get("files", [])
        for uploaded in files:
            script_type = form.script_type_for(uploaded)
            script = Script(
                uploaded_by=request.user,
                description=description,
                original_name=uploaded.name,
                script_type=script_type,
            )
            script.file.save(uploaded.name, uploaded, save=False)
            script.save()
            if tags:
                script.tags.set(tags)
        messages.success(request, f"Uploaded {len(files)} script(s) successfully.")
        return redirect("script_list")

    context = _build_script_context(
        request,
        upload_form=form,
        open_modal="upload",
    )
    return render(request, "scripts/list.html", context, status=400)


@login_required
def script_delete(request, pk):
    """Delete a script if the user has permission."""
    script = get_object_or_404(Script, pk=pk)
    if not (request.user.is_staff or script.uploaded_by_id == request.user.id):
        messages.error(request, "You do not have permission to delete this script.")
        return redirect("script_list")
    if request.method != "POST":
        return redirect("script_list")

    form = ScriptDeleteForm(request.POST, expected=script.filename)
    if form.is_valid():
        filename = script.filename
        script.file.delete(save=False)
        script.delete()
        messages.success(request, f"Script '{filename}' deleted.")
        return redirect("script_list")

    context = _build_script_context(
        request,
        delete_form=form,
        delete_target=script,
        open_modal="delete",
    )
    return render(request, "scripts/list.html", context, status=400)


@login_required
def project_list(request):
    """Render the project list and handle project creation."""
    user = request.user
    if user.is_staff:
        projects = Project.objects.all().order_by("-created_at")
    else:
        projects = (
            Project.objects.filter(
                Q(owner=user) | Q(allow_all_viewers=True) | Q(shared_with__user=user)
            )
            .distinct()
            .order_by("-created_at")
        )
    form = ProjectForm(request.POST or None)
    if request.method == "POST":
        if form.is_valid():
            project = form.save(commit=False)
            project.owner = request.user
            if Project.objects.filter(owner=request.user, name=project.name).exists():
                form.add_error("name", "You already have a project with this name.")
            else:
                project.save()
                messages.success(request, "Project created. Add scripts to define your pipeline.")
                return redirect("project_detail", slug=project.slug)
        messages.error(request, "Please correct the errors below.")
    else:
        form = ProjectForm()
    owned_ids = set(Project.objects.filter(owner=user).values_list("id", flat=True))
    shared_ids = set(ProjectShare.objects.filter(user=user).values_list("project_id", flat=True))
    return render(
        request,
        "projects/list.html",
        {
            "projects": projects,
            "form": form,
            "owned_project_ids": list(owned_ids),
            "shared_project_ids": list(shared_ids),
        },
    )


@login_required
def project_detail(request, slug):
    """Render project detail and handle project actions."""
    project = get_object_or_404(Project, slug=slug)
    if not project.user_can_view(request.user):
        raise Http404

    form_prefixes = {
        Script.ScriptType.TERRAFORM: {"select": "tf_select", "upload": "tf_upload"},
        Script.ScriptType.ANSIBLE: {"select": "ans_select", "upload": "ans_upload"},
    }
    terraform_select_form = ProjectScriptSelectionForm(
        script_type=Script.ScriptType.TERRAFORM,
        prefix=form_prefixes[Script.ScriptType.TERRAFORM]["select"],
    )
    terraform_upload_form = ProjectScriptUploadForm(
        script_type=Script.ScriptType.TERRAFORM,
        prefix=form_prefixes[Script.ScriptType.TERRAFORM]["upload"],
    )
    ansible_select_form = ProjectScriptSelectionForm(
        script_type=Script.ScriptType.ANSIBLE,
        prefix=form_prefixes[Script.ScriptType.ANSIBLE]["select"],
    )
    ansible_upload_form = ProjectScriptUploadForm(
        script_type=Script.ScriptType.ANSIBLE,
        prefix=form_prefixes[Script.ScriptType.ANSIBLE]["upload"],
    )
    file_upload_form = ProjectFileUploadForm(prefix="file_upload")
    run_history = list(
        project.runs.select_related("project", "requested_by")
        .prefetch_related("steps__project_script")
    )
    latest_run = run_history[0] if run_history else None
    latest_steps = list(latest_run.steps.all()) if latest_run else []

    can_manage = project.user_can_manage(request.user)
    can_run = project.user_can_run(request.user)

    if request.method == "POST":
        if not can_manage:
            messages.error(request, "You do not have permission to modify this project.")
            return redirect("project_detail", slug=project.slug)
        action = request.POST.get("action")
        script_type = request.POST.get("script_type")
        valid_types = {
            Script.ScriptType.TERRAFORM,
            Script.ScriptType.ANSIBLE,
        }
        if action in {"add-existing", "upload"} and script_type not in valid_types:
            messages.error(request, "Unknown script type.")
            return redirect("project_detail", slug=project.slug)

        if action == "add-existing":
            if script_type == Script.ScriptType.TERRAFORM:
                terraform_select_form = ProjectScriptSelectionForm(
                    request.POST,
                    script_type=Script.ScriptType.TERRAFORM,
                    prefix=form_prefixes[Script.ScriptType.TERRAFORM]["select"],
                )
                target_form = terraform_select_form
            else:
                ansible_select_form = ProjectScriptSelectionForm(
                    request.POST,
                    script_type=Script.ScriptType.ANSIBLE,
                    prefix=form_prefixes[Script.ScriptType.ANSIBLE]["select"],
                )
                target_form = ansible_select_form
            if target_form.is_valid():
                script = target_form.cleaned_data["script"]
                already_added = ProjectScript.objects.filter(
                    project=project,
                    base_script=script,
                ).exists()
                if already_added:
                    messages.info(request, "This script is already in the project.")
                else:
                    try:
                        project.add_shared_script(script, added_by=request.user)
                        messages.success(request, f"Added '{script.original_name or script.filename}' to the pipeline.")
                    except ValueError as exc:
                        messages.error(request, str(exc))
                return redirect("project_detail", slug=project.slug)
            messages.error(request, "Unable to add that script.")

        elif action == "upload":
            if script_type == Script.ScriptType.TERRAFORM:
                terraform_upload_form = ProjectScriptUploadForm(
                    request.POST,
                    request.FILES,
                    script_type=Script.ScriptType.TERRAFORM,
                    prefix=form_prefixes[Script.ScriptType.TERRAFORM]["upload"],
                )
                target_form = terraform_upload_form
            else:
                ansible_upload_form = ProjectScriptUploadForm(
                    request.POST,
                    request.FILES,
                    script_type=Script.ScriptType.ANSIBLE,
                    prefix=form_prefixes[Script.ScriptType.ANSIBLE]["upload"],
                )
                target_form = ansible_upload_form
            if target_form.is_valid():
                try:
                    uploaded_files = target_form.cleaned_data["files"]
                    description = target_form.cleaned_data.get("description", "")
                    for uploaded in uploaded_files:
                        project.add_uploaded_script(
                            uploaded,
                            script_type=script_type,
                            description=description,
                            added_by=request.user,
                        )
                    messages.success(request, f"Uploaded {len(uploaded_files)} script(s) to the project.")
                except ValueError as exc:
                    messages.error(request, str(exc))
                return redirect("project_detail", slug=project.slug)
            messages.error(request, "Could not upload that script.")

        elif action == "upload-file":
            file_upload_form = ProjectFileUploadForm(
                request.POST,
                request.FILES,
                prefix="file_upload",
            )
            if file_upload_form.is_valid():
                uploaded_files = file_upload_form.cleaned_data["files"]
                description = file_upload_form.cleaned_data.get("description", "")
                try:
                    for file_obj in uploaded_files:
                        project.add_supporting_file(
                            file_obj,
                            description=description,
                            added_by=request.user,
                        )
                except ValueError as exc:
                    file_upload_form.add_error("files", str(exc))
                else:
                    messages.success(request, f"Uploaded {len(uploaded_files)} file(s) to the project.")
                    return redirect("project_detail", slug=project.slug)
            messages.error(request, "Unable to upload that file.")

        elif action == "set-playbook":
            script_id = request.POST.get("playbook_script")
            playbook_script_obj = get_object_or_404(
                ProjectScript,
                pk=script_id,
                project=project,
                script_type=Script.ScriptType.ANSIBLE,
            )
            try:
                project.assign_playbook_script(playbook_script_obj)
                messages.success(request, f"'{playbook_script_obj.display_name}' set as playbook.")
            except ValueError as exc:
                messages.error(request, str(exc))
            return redirect("project_detail", slug=project.slug)

        elif action == "clear-playbook":
            project.clear_playbook_script()
            messages.info(request, "Playbook selection cleared.")
            return redirect("project_detail", slug=project.slug)

    terraform_scripts = list(project.terraform_scripts())
    playbook_script = project.playbook_script()
    ansible_scripts = list(
        project.ansible_scripts().exclude(is_playbook=True)
    )
    has_active_run = project.has_active_run()
    scripts_exist = bool(terraform_scripts or ansible_scripts or playbook_script)
    project_files = list(project.files.all())
    project_artifacts = _collect_project_artifacts(project)
    supporting_file_count = len(project_files) + len(project_artifacts)
    context = {
        "project": project,
        "terraform_scripts": terraform_scripts,
        "ansible_scripts": ansible_scripts,
        "playbook_script": playbook_script,
        "terraform_select_form": terraform_select_form,
        "terraform_upload_form": terraform_upload_form,
        "ansible_select_form": ansible_select_form,
        "ansible_upload_form": ansible_upload_form,
        "file_upload_form": file_upload_form,
        "project_files": project_files,
        "project_artifacts": project_artifacts,
        "supporting_file_count": supporting_file_count,
        "latest_run": latest_run,
        "latest_steps": latest_steps,
        "run_history": run_history,
        "has_active_run": has_active_run,
        "run_disabled": has_active_run or not scripts_exist,
        "destroy_disabled": has_active_run or not terraform_scripts,
        "can_manage": can_manage,
        "can_run": can_run,
        "pipeline_mode_choices": ProjectRun.PipelineMode.choices,
        "default_pipeline_mode": ProjectRun.PipelineMode.FULL,
        "constants": {
            "TERRAFORM": Script.ScriptType.TERRAFORM,
            "ANSIBLE": Script.ScriptType.ANSIBLE,
        },
    }
    return render(request, "projects/detail.html", context)


@login_required
def project_script_delete(request, slug, pk):
    """Remove a script from a project pipeline."""
    project = get_object_or_404(Project, slug=slug)
    if not project.user_can_manage(request.user):
        raise Http404
    project_script = get_object_or_404(ProjectScript, pk=pk, project=project)
    if request.method == "POST":
        was_inventory = project_script.is_inventory
        was_playbook = project_script.is_playbook
        project_script.file.delete(save=False)
        project_script.delete()
        if was_inventory:
            project.clear_inventory_script()
        if was_playbook:
            project.clear_playbook_script()
        messages.info(request, "Script removed from the project.")
    return redirect("project_detail", slug=project.slug)


@login_required
def project_script_download(request, slug, pk):
    """Download a script attached to a project."""
    project = get_object_or_404(Project, slug=slug)
    if not project.user_can_view(request.user):
        raise Http404
    project_script = get_object_or_404(ProjectScript, pk=pk, project=project)
    if not project_script.file:
        raise Http404
    try:
        handle = project_script.file.open("rb")
    except OSError as exc:
        raise Http404 from exc
    download_name = project_script.display_name or Path(project_script.file.name).name
    return FileResponse(handle, as_attachment=True, filename=download_name)


@login_required
def project_run_pipeline_view(request, slug):
    """Kick off a pipeline run for a project."""
    project = get_object_or_404(Project, slug=slug)
    if not (project.user_can_manage(request.user) or project.user_can_run(request.user)):
        raise Http404
    if request.method != "POST":
        return redirect("project_detail", slug=project.slug)
    if not project.project_scripts.exists():
        messages.error(request, "Add at least one script before running the pipeline.")
        return redirect("project_detail", slug=project.slug)
    if project.has_active_run():
        messages.warning(request, "A run is already in progress for this project.")
        return redirect("project_detail", slug=project.slug)

    requested_mode = request.POST.get("pipeline_mode") or ProjectRun.PipelineMode.FULL
    if requested_mode not in ProjectRun.PipelineMode.values:
        requested_mode = ProjectRun.PipelineMode.FULL

    run = ProjectRun.objects.create(
        project=project,
        requested_by=request.user,
        run_type=ProjectRun.RunType.APPLY,
        pipeline_mode=requested_mode,
    )
    task_result = run_project_pipeline.delay(run.pk)
    run.celery_task_id = task_result.id
    run.save(update_fields=["celery_task_id", "updated_at"])
    messages.success(request, "Pipeline started. Status will update automatically.")
    return redirect("project_detail", slug=project.slug)


@login_required
def project_file_delete(request, slug, pk):
    """Delete a supporting file from a project."""
    project = get_object_or_404(Project, slug=slug)
    if not project.user_can_manage(request.user):
        raise Http404
    project_file = get_object_or_404(ProjectFile, pk=pk, project=project)
    if request.method == "POST":
        project_file.file.delete(save=False)
        project_file.delete()
        messages.info(request, "File removed from the project.")
    return redirect("project_detail", slug=project.slug)


@login_required
def project_artifact_delete(request, slug, rel_path):
    """Delete a generated artifact from a project."""
    project = get_object_or_404(Project, slug=slug)
    if not project.user_can_manage(request.user):
        raise Http404
    if request.method != "POST":
        return redirect("project_detail", slug=project.slug)

    project_dir = project.project_directory()
    try:
        rel = Path(rel_path)
    except (TypeError, ValueError):
        raise Http404
    if rel.is_absolute() or ".." in rel.parts:
        raise Http404

    target = (project_dir / rel).resolve()
    try:
        project_root = project_dir.resolve()
    except OSError:
        raise Http404
    if project_root not in target.parents and target != project_root:
        raise Http404

    known_files = set()
    for script in project.project_scripts.only("file"):
        if script.file and script.file.name:
            known_files.add(Path(script.file.name))
    for uploaded in project.files.only("file"):
        if uploaded.file and uploaded.file.name:
            known_files.add(Path(uploaded.file.name))
    storage_rel = Path(project.slug) / rel
    if storage_rel in known_files:
        messages.error(request, "That file is managed by the project and cannot be removed here.")
        return redirect("project_detail", slug=project.slug)

    if not target.exists() or not target.is_file():
        messages.info(request, "That artifact no longer exists.")
        return redirect("project_detail", slug=project.slug)

    try:
        target.unlink()
        messages.info(request, f"Removed artifact {rel}.")
    except OSError:
        messages.error(request, "Unable to remove that artifact.")
    return redirect("project_detail", slug=project.slug)


@login_required
def project_run_destroy_view(request, slug):
    """Start a Terraform destroy run for a project."""
    project = get_object_or_404(Project, slug=slug)
    if not project.user_can_manage(request.user):
        raise Http404
    if request.method != "POST":
        return redirect("project_detail", slug=project.slug)
    if not project.terraform_scripts().exists():
        messages.error(request, "No Terraform scripts available to destroy.")
        return redirect("project_detail", slug=project.slug)
    if project.has_active_run():
        messages.warning(request, "A run is already in progress for this project.")
        return redirect("project_detail", slug=project.slug)

    run = ProjectRun.objects.create(
        project=project,
        requested_by=request.user,
        run_type=ProjectRun.RunType.DESTROY,
        pipeline_mode=ProjectRun.PipelineMode.TERRAFORM_ONLY,
    )
    task_result = run_project_pipeline.delay(run.pk)
    run.celery_task_id = task_result.id
    run.save(update_fields=["celery_task_id", "updated_at"])
    messages.success(request, "Terraform destroy started. Status will update automatically.")
    return redirect("project_detail", slug=project.slug)


@login_required
def project_run_cancel_view(request, slug):
    """Cancel the most recent active pipeline run for a project."""
    project = get_object_or_404(Project, slug=slug)
    if not (project.user_can_manage(request.user) or project.user_can_run(request.user)):
        raise Http404
    if request.method != "POST":
        return redirect("project_detail", slug=project.slug)

    run = (
        project.runs.filter(status__in=[ProjectRun.Status.PENDING, ProjectRun.Status.RUNNING])
        .order_by("-created_at")
        .first()
    )
    if not run:
        messages.info(request, "No active run to cancel.")
        return redirect("project_detail", slug=project.slug)

    run.cancel_requested = True
    run.status = ProjectRun.Status.CANCELED
    run.message = "Run canceled by user."
    run.finished_at = timezone.now()
    run.canceled_at = run.finished_at
    run.save(
        update_fields=[
            "cancel_requested",
            "status",
            "message",
            "finished_at",
            "canceled_at",
            "updated_at",
        ]
    )
    ProjectRunStep.objects.filter(
        run=run,
        status__in=[ProjectRunStep.Status.PENDING, ProjectRunStep.Status.RUNNING],
    ).update(
        status=ProjectRunStep.Status.CANCELED,
        finished_at=run.finished_at,
        output="Canceled by user.",
    )
    if run.celery_task_id:
        celery_app.control.revoke(run.celery_task_id, terminate=True, signal="SIGTERM")
    messages.info(request, "Run canceled.")
    return redirect("project_detail", slug=project.slug)


@login_required
def project_settings(request, slug):
    """Render and update project visibility and sharing settings."""
    project = get_object_or_404(Project, slug=slug)
    if not project.user_can_manage(request.user):
        raise Http404

    visibility_form = ProjectVisibilityForm(
        initial={
            "allow_all_viewers": project.allow_all_viewers,
            "notify_on_run": project.notify_on_run,
        }
    )
    share_form = ProjectShareForm(project=project)
    shares = project.shared_with.select_related("user", "added_by")

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "update-visibility":
            visibility_form = ProjectVisibilityForm(request.POST)
            if visibility_form.is_valid():
                project.allow_all_viewers = visibility_form.cleaned_data["allow_all_viewers"]
                project.notify_on_run = visibility_form.cleaned_data["notify_on_run"]
                project.save(update_fields=["allow_all_viewers", "notify_on_run", "updated_at"])
                messages.success(request, "Visibility updated.")
                return redirect("project_settings", slug=project.slug)
            messages.error(request, "Unable to update visibility.")

        elif action == "add-share":
            share_form = ProjectShareForm(request.POST, project=project)
            if share_form.is_valid():
                user = share_form.cleaned_data["user"]
                ProjectShare.objects.create(
                    project=project,
                    user=user,
                    added_by=request.user,
                )
                messages.success(request, f"Granted access to {user.username}.")
                return redirect("project_settings", slug=project.slug)
            messages.error(request, "Unable to add that user.")

        elif action == "remove-share":
            share_id = request.POST.get("share_id")
            share = get_object_or_404(ProjectShare, pk=share_id, project=project)
            share.delete()
            messages.info(request, f"Removed access for {share.user.username}.")
            return redirect("project_settings", slug=project.slug)
        elif action == "toggle-share-run":
            share_id = request.POST.get("share_id")
            share = get_object_or_404(ProjectShare, pk=share_id, project=project)
            share.can_run = request.POST.get("can_run") == "run"
            share.save(update_fields=["can_run"])
            messages.success(request, f"Updated run access for {share.user.username}.")
            return redirect("project_settings", slug=project.slug)

    return render(
        request,
        "projects/settings.html",
        {
            "project": project,
            "visibility_form": visibility_form,
            "share_form": share_form,
            "shares": shares,
        },
    )


@login_required
def project_delete(request, slug):
    """Delete a project and optionally run terraform destroy."""
    project = get_object_or_404(Project, slug=slug)
    if not project.user_can_manage(request.user):
        raise Http404

    if request.method == "POST":
        form = ProjectDeleteForm(request.POST)
        if form.is_valid():
            run_destroy = form.cleaned_data["run_destroy"]
            if run_destroy and project.terraform_scripts().exists():
                try:
                    run_terraform_destroy_now(project)
                except Exception as exc:  # noqa: BLE001
                    form.add_error(None, f"Terraform destroy failed: {exc}")
                    return render(
                        request,
                        "projects/delete.html",
                        {"project": project, "form": form},
                        status=400,
                    )
            elif run_destroy:
                messages.warning(request, "No Terraform scripts found; skipping destroy.")

            project_path = project.project_directory()
            project_name = project.name
            project.delete()
            shutil.rmtree(project_path, ignore_errors=True)
            messages.success(request, f"Project '{project_name}' deleted.")
            return redirect("project_list")
    else:
        form = ProjectDeleteForm()

    return render(
        request,
        "projects/delete.html",
        {
            "project": project,
            "form": form,
        },
    )
