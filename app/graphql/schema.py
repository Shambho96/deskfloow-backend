import strawberry
from strawberry.extensions import DisableIntrospection, QueryDepthLimiter

from app.config import settings
from app.graphql.logging_extension import GraphQLLoggerExtension
from app.graphql.mutations.guest_mutations import GuestMutation
from app.graphql.mutations.operations_mutations import OperationsMutation
from app.graphql.mutations.pos_mutations import PosMutation
from app.graphql.mutations.report_automation_mutations import ReportAutomationMutation
from app.graphql.mutations.reporting_mutations import ReportingMutation
from app.graphql.mutations.room_mutations import RoomMutation
from app.graphql.mutations.settings_ops_mutations import SettingsOpsMutation
from app.graphql.mutations.user_mutations import UserMutation
from app.graphql.queries.analytics_queries import AnalyticsQuery
from app.graphql.queries.guest_queries import GuestQuery
from app.graphql.queries.operations_queries import OperationsQuery
from app.graphql.queries.pos_queries import PosQuery
from app.graphql.queries.report_automation_queries import ReportAutomationQuery
from app.graphql.queries.reporting_queries import ReportingQuery
from app.graphql.queries.room_queries import RoomQuery
from app.graphql.queries.settings_ops_queries import SettingsOpsQuery
from app.graphql.queries.user_queries import UserQuery


@strawberry.type
class Query(
    UserQuery,
    RoomQuery,
    OperationsQuery,
    GuestQuery,
    AnalyticsQuery,
    ReportingQuery,
    ReportAutomationQuery,
    SettingsOpsQuery,
    PosQuery,
):
    """Root GraphQL Query Schema."""

    pass


@strawberry.type
class Mutation(
    UserMutation,
    RoomMutation,
    OperationsMutation,
    GuestMutation,
    ReportingMutation,
    ReportAutomationMutation,
    SettingsOpsMutation,
    PosMutation,
):
    """Root GraphQL Mutation Schema."""

    pass


extensions = [GraphQLLoggerExtension, QueryDepthLimiter(max_depth=10)]
if settings.ENVIRONMENT.strip().lower() not in ("development", "local", "test"):
    extensions.append(DisableIntrospection())

schema = strawberry.Schema(query=Query, mutation=Mutation, extensions=extensions)
