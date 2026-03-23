from django.contrib import admin

from .models import (
    Project,
    ProjectFile,
    ProjectRun,
    ProjectRunStep,
    ProjectScript,
    ProjectShare,
    Script,
    Tag,
)


@admin.register(Tag)
class TagAdmin(admin.ModelAdmin):
    list_display = ("name", "color", "created_at")
    search_fields = ("name",)


@admin.register(Script)
class ScriptAdmin(admin.ModelAdmin):
    list_display = ("original_name", "script_type", "uploaded_by", "uploaded_at")
    list_filter = ("script_type", "uploaded_at")
    search_fields = ("original_name", "description")


class ProjectScriptInline(admin.TabularInline):
    model = ProjectScript
    extra = 0


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ("name", "owner", "created_at")
    search_fields = ("name", "description")
    prepopulated_fields = {"slug": ("name",)}
    inlines = [ProjectScriptInline]


@admin.register(ProjectRun)
class ProjectRunAdmin(admin.ModelAdmin):
    list_display = ("project", "status", "run_type", "pipeline_mode", "started_at", "finished_at")
    list_filter = ("status", "run_type", "pipeline_mode")
    search_fields = ("project__name",)


@admin.register(ProjectRunStep)
class ProjectRunStepAdmin(admin.ModelAdmin):
    list_display = ("run", "project_script", "status", "order")
    list_filter = ("status", "project_script__script_type")


@admin.register(ProjectFile)
class ProjectFileAdmin(admin.ModelAdmin):
    list_display = ("original_name", "project", "uploaded_at")
    list_filter = ("uploaded_at",)
    search_fields = ("original_name", "project__name")


@admin.register(ProjectShare)
class ProjectShareAdmin(admin.ModelAdmin):
    list_display = ("project", "user", "can_run", "created_at")
    search_fields = ("project__name", "user__username")
