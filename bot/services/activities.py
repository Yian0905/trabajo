from bot.services.activity_operations import ActivityOperations
from bot.services.compositions import CompositionOperations
from bot.services.constants import ACTIVITY_CATEGORIES, ACTIVITY_STATES
from bot.services.enrollments import EnrollmentOperations
from bot.services.records import ActivityRecordOperations
from bot.services.role_signups import RoleSignupOperations
from bot.services.reporting import ReportingOperations
from bot.services.settlements import SettlementOperations
from bot.services.storage import StorageOperations


class ActivityService(
    ActivityOperations,
    CompositionOperations,
    EnrollmentOperations,
    ActivityRecordOperations,
    StorageOperations,
    ReportingOperations,
    SettlementOperations,
    RoleSignupOperations,
):
    pass
