from governance import admin
from governance.meetings.models import AgendaItem, Election, Meeting, Tension


class AgendaItemInline(admin.TabularInline):
    model = AgendaItem
    extra = 0
    fields = ["position", "label", "owner", "proposal", "is_completed", "outcome"]
    raw_id_fields = ["owner", "proposal"]


class ElectionInline(admin.TabularInline):
    model = Election
    extra = 0
    raw_id_fields = ["role", "user"]


@admin.register(Meeting)
class MeetingAdmin(admin.ModelAdmin):
    list_display = ["__str__", "kind", "circle", "started_at", "ended_at"]
    list_filter = ["kind"]
    search_fields = ["circle__name", "minutes"]
    date_hierarchy = "started_at"
    raw_id_fields = [
        "circle",
        "secretary",
        "called_by",
        "current_item",
        "invited_roles",
        "attendees",
    ]
    inlines = [AgendaItemInline, ElectionInline]


@admin.register(AgendaItem)
class AgendaItemAdmin(admin.ModelAdmin):
    list_display = ["label", "meeting", "owner", "is_completed"]
    list_filter = ["is_completed"]
    search_fields = ["label", "outcome"]
    raw_id_fields = ["meeting", "owner", "proposal"]


@admin.register(Election)
class ElectionAdmin(admin.ModelAdmin):
    list_display = ["role", "user", "term_ends_on", "meeting"]
    search_fields = ["role__name", "user__full_name"]
    raw_id_fields = ["meeting", "role", "user"]


@admin.register(Tension)
class TensionAdmin(admin.ModelAdmin):
    list_display = ["title", "circle", "owner", "created_at", "agenda_item"]
    search_fields = ["title", "description", "circle__name"]
    raw_id_fields = ["circle", "owner", "agenda_item"]

    def get_queryset(self, request):
        # Not others' private ones, like the pages (decided 2026-11-28)
        return super().get_queryset(request).visible_to(request.user)
