import re
from pathlib import Path

from django import forms
from django.contrib.auth.models import User
from django.db.models import Q

from .models import Project, Script, Tag


class MultiFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    widget = MultiFileInput

    def clean(self, data, initial=None):
        """Validate uploads and return a list of cleaned files."""
        if not data:
            raise forms.ValidationError("Select at least one file.")
        files = data if isinstance(data, (list, tuple)) else [data]
        cleaned_files = []
        errors = []
        for uploaded in files:
            try:
                cleaned_files.append(super().clean(uploaded, initial))
            except forms.ValidationError as exc:
                errors.extend(exc.error_list)
        if errors:
            raise forms.ValidationError(errors)
        return cleaned_files


class RegistrationForm(forms.ModelForm):
    password = forms.CharField(
        label="Password",
        widget=forms.PasswordInput,
        help_text="At least 8 characters with one special character.",
    )
    password_confirm = forms.CharField(
        label="Confirm Password",
        widget=forms.PasswordInput,
    )

    class Meta:
        model = User
        fields = ("username", "email")
        widgets = {
            "username": forms.TextInput(attrs={"autofocus": True, "class": "form-control"}),
            "email": forms.EmailInput(attrs={"class": "form-control"}),
        }

    def __init__(self, *args, **kwargs):
        """Initialize form fields and apply bootstrap classes."""
        super().__init__(*args, **kwargs)
        self.fields["password"].widget.attrs.update({"class": "form-control"})
        self.fields["password_confirm"].widget.attrs.update({"class": "form-control"})

    def clean_username(self):
        """Validate the username for presence, length, and uniqueness."""
        username = self.cleaned_data.get("username", "").strip()
        if not username:
            raise forms.ValidationError("Please enter a valid username.")
        if len(username) > 30:
            raise forms.ValidationError("Username must be 30 characters or fewer.")
        if User.objects.filter(username=username).exists():
            raise forms.ValidationError("This username is already taken.")
        return username

    def clean_email(self):
        """Validate that the email is provided and unused."""
        email = self.cleaned_data.get("email")
        if not email:
            raise forms.ValidationError("Please supply an email address.")
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("This email is already registered.")
        return email

    def clean_password(self):
        """Enforce password length and special character requirements."""
        password = self.cleaned_data.get("password", "")
        if len(password) < 8:
            raise forms.ValidationError("Password must be at least 8 characters long.")
        if not re.search(r"[^\w\s]", password):
            raise forms.ValidationError("Include at least one special character.")
        return password

    def clean(self):
        """Ensure the password confirmation matches."""
        cleaned_data = super().clean()
        password = cleaned_data.get("password")
        password_confirm = cleaned_data.get("password_confirm")
        if password and password_confirm and password != password_confirm:
            self.add_error("password_confirm", "Passwords do not match.")
        return cleaned_data

    def save(self, commit=True):
        """Create the user with a hashed password."""
        user = super().save(commit=False)
        user.username = self.cleaned_data["username"]
        user.set_password(self.cleaned_data["password"])
        if commit:
            user.save()
        return user


class TagForm(forms.ModelForm):
    class Meta:
        model = Tag
        fields = ("name", "color", "description")
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "maxlength": 50}),
            "color": forms.TextInput(
                attrs={
                    "class": "form-control form-control-color",
                    "type": "color",
                    "value": "#0d6efd",
                    "title": "Choose tag colour",
                }
            ),
            "description": forms.Textarea(
                attrs={"class": "form-control", "rows": 3, "placeholder": "Add a short description (optional)"}
            ),
        }

    def __init__(self, *args, **kwargs):
        """Set autofocus on the tag name field."""
        super().__init__(*args, **kwargs)
        self.fields["name"].widget.attrs.setdefault("autofocus", True)

    def clean_name(self):
        """Require a non-empty tag name."""
        name = self.cleaned_data.get("name", "").strip()
        if not name:
            raise forms.ValidationError("Please provide a tag name.")
        return name

    def clean_color(self):
        """Validate and normalize the hex color value."""
        color = self.cleaned_data.get("color", "").strip()
        if not color.startswith("#") or len(color) != 7:
            raise forms.ValidationError("Please pick a valid hex colour (e.g. #1a2b3c).")
        return color.lower()


class TagDeleteForm(forms.Form):
    confirm_text = forms.CharField(
        label="Confirmation",
        max_length=100,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": ""}),
    )

    def __init__(self, *args, expected="", **kwargs):
        """Capture expected confirmation text and set helper text."""
        self.expected = expected
        super().__init__(*args, **kwargs)
        placeholder = f'Type "{expected}" to confirm' if expected else "Type the tag name to confirm"
        self.fields["confirm_text"].widget.attrs["placeholder"] = placeholder
        if expected:
            self.fields["confirm_text"].help_text = f'Type "{expected}" to confirm deletion.'

    def clean_confirm_text(self):
        """Validate the confirmation text when expected is set."""
        text = self.cleaned_data.get("confirm_text", "").strip()
        if self.expected and text != self.expected:
            raise forms.ValidationError("Confirmation text does not match the tag name.")
        return text


class ScriptUploadForm(forms.Form):
    tags = forms.ModelMultipleChoiceField(
        queryset=Tag.objects.none(),
        required=False,
        widget=forms.SelectMultiple(attrs={"class": "form-select"}),
    )
    files = MultipleFileField(
        widget=MultiFileInput(
            attrs={
                "class": "form-control",
                "accept": ".tf,.tfvars,.yml,.yaml,.ini,.cfg",
            }
        ),
        label="Files",
    )
    description = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={"class": "form-control", "rows": 3, "placeholder": "Describe the script (optional)"}
        ),
    )

    SCRIPT_TYPE_MAP = {
        ".yml": Script.ScriptType.ANSIBLE,
        ".yaml": Script.ScriptType.ANSIBLE,
        ".ini": Script.ScriptType.ANSIBLE,
        ".cfg": Script.ScriptType.ANSIBLE,
        ".tf": Script.ScriptType.TERRAFORM,
        ".tfvars": Script.ScriptType.TERRAFORM,
    }

    ALLOWED_EXTENSIONS = {".yml", ".yaml", ".json", ".tf", ".tfvars", ".ini", ".cfg"}

    def __init__(self, *args, **kwargs):
        """Load tag choices and reset detected type mapping."""
        super().__init__(*args, **kwargs)
        self.fields["tags"].queryset = Tag.objects.order_by("name")
        self._detected_types = {}

    def clean_files(self):
        """Validate files and record detected script types."""
        uploaded_files = self.cleaned_data.get("files") or []
        if not uploaded_files:
            raise forms.ValidationError("Please select at least one file to upload.")
        for uploaded in uploaded_files:
            extension = Path(uploaded.name).suffix.lower()
            if extension not in self.ALLOWED_EXTENSIONS:
                allowed = ", ".join(sorted(self.ALLOWED_EXTENSIONS))
                raise forms.ValidationError(f"Unsupported file type. Allowed extensions: {allowed}")
            self._detected_types[uploaded.name] = self.SCRIPT_TYPE_MAP.get(extension, Script.ScriptType.OTHER)
        return uploaded_files

    def script_type_for(self, uploaded_file):
        """Return the detected script type for a given upload."""
        return self._detected_types.get(uploaded_file.name, Script.ScriptType.OTHER)


class ScriptDeleteForm(forms.Form):
    confirm_text = forms.CharField(
        label="Confirmation",
        max_length=200,
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": ""}),
    )

    def __init__(self, *args, expected="", **kwargs):
        """Capture expected confirmation text and set helper text."""
        self.expected = expected
        super().__init__(*args, **kwargs)
        placeholder = f'Type "{expected}" to confirm' if expected else "Type the file name to confirm"
        self.fields["confirm_text"].widget.attrs["placeholder"] = placeholder
        if expected:
            self.fields["confirm_text"].help_text = f'Type "{expected}" to confirm deletion.'

    def clean_confirm_text(self):
        """Validate the confirmation text when expected is set."""
        text = self.cleaned_data.get("confirm_text", "").strip()
        if self.expected and text != self.expected:
            raise forms.ValidationError("Confirmation text does not match the file name.")
        return text


class ProjectForm(forms.ModelForm):
    class Meta:
        model = Project
        fields = ("name", "description")
        widgets = {
            "name": forms.TextInput(attrs={"class": "form-control", "placeholder": "My Project"}),
            "description": forms.Textarea(
                attrs={"class": "form-control", "rows": 3, "placeholder": "Describe what this pipeline does (optional)"}
            ),
        }

    def clean_name(self):
        """Ensure the project name is provided."""
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise forms.ValidationError("Please provide a project name.")
        return name


class ProjectScriptSelectionForm(forms.Form):
    script = forms.ModelChoiceField(
        queryset=Script.objects.none(),
        widget=forms.Select(attrs={"class": "form-select form-select-sm"}),
        label="Available scripts",
    )

    def __init__(self, *args, script_type=Script.ScriptType.TERRAFORM, **kwargs):
        """Filter scripts by type and set the empty label."""
        super().__init__(*args, **kwargs)
        self.script_type = script_type
        self.fields["script"].queryset = Script.objects.filter(
            script_type=script_type
        ).order_by("original_name")
        self.fields["script"].empty_label = f"Select a {script_type.title()} script"

    def clean_script(self):
        """Validate the selected script matches the requested type."""
        script = self.cleaned_data.get("script")
        if script and script.script_type != self.script_type:
            raise forms.ValidationError("Selected script does not match the requested type.")
        if script and script.script_type not in {
            Script.ScriptType.ANSIBLE,
            Script.ScriptType.TERRAFORM,
        }:
            raise forms.ValidationError("Only Terraform or Ansible scripts can be used in projects.")
        return script


class ProjectScriptUploadForm(forms.Form):
    files = MultipleFileField(
        widget=MultiFileInput(
            attrs={
                "class": "form-control",
                "accept": ".tf,.tfvars,.yml,.yaml,.ini,.cfg",
            }
        ),
        label="Files",
    )
    description = forms.CharField(
        required=False,
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 2,
                "placeholder": "Optional description shown on the pipeline",
            }
        ),
    )

    def __init__(self, *args, script_type=Script.ScriptType.TERRAFORM, **kwargs):
        """Store the script type for extension validation."""
        super().__init__(*args, **kwargs)
        self.script_type = script_type

    def clean_files(self):
        """Validate file extensions for the configured script type."""
        uploaded_files = self.cleaned_data.get("files") or []
        if not uploaded_files:
            raise forms.ValidationError("Please choose at least one file to upload.")
        allowed = {".tf", ".tfvars"} if self.script_type == Script.ScriptType.TERRAFORM else {".yml", ".yaml", ".ini", ".cfg"}
        for uploaded in uploaded_files:
            extension = Path(uploaded.name).suffix.lower()
            if extension not in allowed:
                raise forms.ValidationError(
                    f"{self.script_type.title()} uploads must be one of: {', '.join(sorted(allowed))}."
                )
        return uploaded_files


class ProjectFileUploadForm(forms.Form):
    files = MultipleFileField(
        widget=MultiFileInput(attrs={"class": "form-control"}),
        label="Files",
    )
    description = forms.CharField(
        required=False,
        max_length=255,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Optional description applied to each file",
            }
        ),
    )


class ProjectVisibilityForm(forms.Form):
    allow_all_viewers = forms.BooleanField(
        required=False,
        label="Allow all authenticated users to view this project",
    )
    notify_on_run = forms.BooleanField(
        required=False,
        label="Email run results to users with run access",
    )


class ProjectShareForm(forms.Form):
    username = forms.CharField(
        label="Username",
        widget=forms.TextInput(attrs={"class": "form-control", "placeholder": "jane.doe"}),
    )

    def __init__(self, *args, project=None, **kwargs):
        """Attach the project for validation checks."""
        self.project = project
        super().__init__(*args, **kwargs)

    def clean_username(self):
        """Resolve username and ensure it is shareable for this project."""
        username = self.cleaned_data.get("username", "").strip()
        if not username:
            raise forms.ValidationError("Enter a username to share with.")
        try:
            user = User.objects.get(username__iexact=username)
        except User.DoesNotExist:
            raise forms.ValidationError("No user with that username was found.")
        if not self.project:
            return user
        if user == self.project.owner:
            raise forms.ValidationError("The project owner already has full access.")
        if self.project.shared_with.filter(user=user).exists():
            raise forms.ValidationError("This user already has access.")
        self.cleaned_data["user"] = user
        return user


class ProjectDeleteForm(forms.Form):
    run_destroy = forms.BooleanField(
        required=False,
        label="Run terraform destroy before deleting",
    )
