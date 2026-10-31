ACTIVITY_CATEGORIES = ("pve", "pvp", "open_world", "gathering")
ACTIVITY_STATES = (
    "draft",
    "open",
    "closed",
    "preparation",
    "in_progress",
    "completed",
    "cancelled",
    "archived",
)
ATTENDANCE_STATES = ("present", "absent", "excused")
RESULT_OUTCOMES = ("success", "failure", "partial", "unknown")
_TRANSITIONS = {
    "draft": {"open", "cancelled"},
    "open": {"closed", "cancelled"},
    "closed": {"preparation", "in_progress", "cancelled"},
    "preparation": {"in_progress", "cancelled"},
    "in_progress": {"completed"},
    "completed": {"archived"},
    "cancelled": set(),
    "archived": set(),
}
