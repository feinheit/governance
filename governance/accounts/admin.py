from django.contrib.auth.models import Group
from django.db.models.deletion import Collector, ProtectedError, RestrictedError
from django.utils import timezone

from governance import admin
from governance.accounts.models import APIToken, User
from governance.audit.models import LoggedAction
from governance.roles.assignments import end_assignments_of
from governance.roles.models import Assignment


# Users have no groups or permissions: admins may do everything
admin.site.unregister(Group)


def has_traces(user):
    """Whether deleting the user loses something besides their API tokens:
    data referring to them, changes they made or assignments they had (the
    audit log keeps them, the history shows them)"""
    collector = Collector(using="default")
    try:
        collector.collect([user])
    except ProtectedError, RestrictedError:
        return True
    if (
        set(collector.data) - {User, APIToken}
        or collector.field_updates
        # Deleted in bulk, e.g. meetings' attendees
        or any(
            qs.model is not APIToken and qs.exists() for qs in collector.fast_deletes
        )
    ):
        return True
    ours = {User._meta.db_table, APIToken._meta.db_table}
    return (
        LoggedAction.objects
        .filter(user_name__startswith=f"user-{user.pk}-")
        .exclude(table_name__in=ours)
        .exists()
        or LoggedAction.objects
        .for_model(Assignment)
        .filter(row_data__user_id=str(user.pk))
        .exists()
    )


@admin.register(User)
class UserAdmin(admin.ReadWriteModelAdmin):
    """Admins add people and deactivate those who leave (not deleting them:
    their proposals and the history stay); only those added by mistake,
    without any traces, are deleted"""

    list_display = ["full_name", "short_name", "email", "is_active", "is_admin"]
    list_filter = ["is_active", "is_admin"]
    search_fields = ["full_name", "short_name", "email"]
    exclude = ["password", "last_login"]

    def has_delete_permission(self, request, obj=None):
        # Not in bulk (the action checks without an object)
        return obj is not None and not has_traces(obj)

    def save_model(self, request, obj, form, change):
        if change and "is_active" in form.changed_data and not obj.is_active:
            # People leaving don't keep their roles, nor their API tokens
            # (reactivated, an old script's token doesn't work again).
            # Before saving: who led which circle before compares with them
            # still active (inactive people don't lead, ``circle_leads()``)
            end_assignments_of(obj, timezone.localdate())
            APIToken.objects.filter(user=obj).delete()
        super().save_model(request, obj, form, change)


@admin.register(APIToken)
class APITokenAdmin(admin.ModelAdmin):
    """Created on the API tokens page or by ``gov login``, which show the
    secret once; here they can be looked at and deleted"""

    list_display = [
        "title",
        "user",
        "access",
        "created_at",
        "last_used_at",
        "expires_at",
    ]
    list_filter = ["access"]
    search_fields = ["title", "user__full_name", "user__email"]

    def has_delete_permission(self, request, obj=None):
        return True
