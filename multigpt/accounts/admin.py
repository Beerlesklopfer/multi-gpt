from django import forms
from django.contrib import admin, messages
from django.contrib.auth.admin import GroupAdmin, UserAdmin
from django.contrib.auth.forms import AdminUserCreationForm
from django.contrib.auth.models import Group

from multigpt.node import scopes as api_scopes

from .models import Avatar, Role, User, UserGroup

admin.site.unregister(Group)

START_ROLE_KEYS = {Role.ADMIN, Role.ADULT, Role.TEEN, Role.GUEST}


class RoleForm(forms.ModelForm):
    """Rechte für API-Keys als Kästchen statt JSON."""

    api_scopes = forms.MultipleChoiceField(
        label="Erlaubte API-Rechte",
        choices=api_scopes.SCOPE_CHOICES,
        required=False,
        widget=forms.CheckboxSelectMultiple,
        help_text="Höchstmenge für API-Keys dieser Rolle (nur mit „API-Keys/MCP-Zugang“). "
        "Verwalterrechte gibt es über Keys nie; Verzeichnisquellen einlesen dürfen nur "
        "Verwalter.",
    )

    # Kein Meta: Modell und Felder setzt der RoleAdmin (fieldsets).

    def clean_api_scopes(self):
        return api_scopes.clean(self.cleaned_data.get("api_scopes"))


@admin.register(Role)
class RoleAdmin(admin.ModelAdmin):
    form = RoleForm
    list_display = (
        "name",
        "key",
        "is_admin",
        "all_models",
        "can_web_search",
        "can_images",
        "can_music",
        "can_voice",
        "can_upload_documents",
        "can_share",
        "can_compute",
        "can_create_documents",
        "can_use_api",
        "can_use_runner",
        "monthly_budget",
    )
    search_fields = ("name", "key")
    filter_horizontal = ("allowed_models", "allowed_mcp_servers")
    fieldsets = (
        (None, {"fields": ("name", "key", "is_admin")}),
        ("Modelle", {"fields": ("all_models", "allowed_models")}),
        (
            "Funktionen",
            {
                "fields": (
                    "can_web_search",
                    "can_images",
                    "can_music",
                    "music_max_seconds",
                    "can_voice",
                    "can_upload_documents",
                    "can_share",
                    "can_compute",
                    "can_create_documents",
                )
            },
        ),
        ("MCP-Server", {"fields": ("all_mcp_servers", "allowed_mcp_servers")}),
        ("API-Keys und MCP-Zugang (Knoten)", {"fields": ("can_use_api", "api_scopes")}),
        (
            "Runner",
            {
                "fields": (
                    "can_use_runner",
                    "can_use_runner_hosts",
                    "runner_network",
                    ("runner_packages", "runner_rootfs_mb"),
                    ("runner_max_cpus", "runner_max_memory_mb"),
                    ("runner_max_pids", "runner_tmpfs_mb"),
                    ("runner_scratch_mb", "runner_data_mb"),
                    ("runner_max_workspaces", "runner_max_workspace_mb"),
                ),
                "description": "Container auf dem Rechner des Mitglieds (M14). Netz an heißt: "
                "der Container erreicht auch das Heimnetz. Paketquellen: nur freigegebene "
                "Paket-Hosts über einen Proxy, Pakete mit apt_install.",
            },
        ),
        ("Budget und System-Prompt", {"fields": ("monthly_budget", "fixed_system_prompt")}),
    )

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        if change:
            # Runner (M14): verbundene Runner der Mitglieder prüfen ihr Recht sofort neu.
            from multigpt.runner import control

            user_ids = obj.users.filter(runner_tokens__isnull=False).values_list("pk", flat=True)
            for user_id in set(user_ids):
                control.rights_changed(user_id)

    def get_readonly_fields(self, request, obj=None):
        # Die Schlüssel der Startrollen nutzt der Code (Vorgaben, Tests) – nicht änderbar.
        if obj is not None and obj.key in START_ROLE_KEYS:
            return ("key",)
        return ()


class AccountCreationForm(AdminUserCreationForm):
    """Beim Anlegen im Admin ist die Rolle Pflicht (keine stille Vorgabe)."""

    role = forms.ModelChoiceField(queryset=Role.objects.all(), label="Rolle")

    class Meta(AdminUserCreationForm.Meta):
        model = User
        fields = ("username", "role")


@admin.register(User)
class AccountUserAdmin(UserAdmin):
    add_form = AccountCreationForm
    list_display = ("username", "display_name", "role", "is_active", "is_superuser")
    list_filter = ("role", "is_active", "is_superuser", "groups")
    search_fields = ("username", "display_name", "first_name", "last_name", "email")
    list_select_related = ("role",)
    fieldsets = (
        (None, {"fields": ("username", "password")}),
        ("Persönliche Daten", {"fields": ("display_name", "first_name", "last_name", "email")}),
        (
            "Rolle und Optionen",
            {
                "fields": (
                    "role",
                    "monthly_budget_override",
                    "allow_supervision",
                    "auto_read_aloud",
                )
            },
        ),
        (
            "Zugang",
            {"fields": ("is_active", "groups", "is_staff", "is_superuser", "user_permissions")},
        ),
        ("Wichtige Daten", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = (
        (
            None,
            {
                "classes": ("wide",),
                "fields": ("username", "role", "usable_password", "password1", "password2"),
            },
        ),
    )
    actions = ["remove_avatars"]

    @admin.action(description="Profilbilder der gewählten Konten entfernen")
    def remove_avatars(self, request, queryset):
        """Das Konto zeigt danach wieder Initialen (LOP C34). Nur das Bild, sonst nichts."""
        ids = list(queryset.values_list("pk", flat=True))
        Avatar.objects.filter(user_id__in=ids).delete()
        count = User.objects.filter(pk__in=ids, avatar_updated__isnull=False).update(
            avatar_updated=None
        )
        self.message_user(request, f"{count} Profilbild(er) entfernt.", messages.SUCCESS)


@admin.register(UserGroup)
class UserGroupAdmin(GroupAdmin):
    list_display = ("name", "is_default")
    fields = ("name", "is_default", "permissions")
