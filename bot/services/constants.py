ACTIVITY_CATEGORIES = ("pve", "pvp", "open_world", "gathering")
ACTIVITY_STATES = ("open", "closed", "completed", "cancelled", "archived")
ATTENDANCE_STATES = ("present", "absent", "excused")
RESULT_OUTCOMES = ("success", "failure", "partial", "unknown")
_TRANSITIONS = {
    "open": {"closed", "cancelled"},
    "closed": {"completed", "cancelled"},
    "completed": {"archived"},
    "cancelled": set(),
    "archived": set(),
}
