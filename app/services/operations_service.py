"""
Backward-compatible facade for operations services.
Re-exports modularized operations services from app.services.operations.
"""

from app.services.operations import (
    generate_random_code,
    calculate_gst_tax_rate,
    ensure_target_audience_columns,
    get_operations_board,
    get_operations_kanban,
    get_operations_tape_chart,
    get_housekeeping_board,
    validate_room_availability,
    get_reservation_with_relations,
    create_reservation,
    check_in_guest,
    check_out_guest,
    reassign_room,
    settle_folio_payment,
    update_housekeeping_task,
)

__all__ = [
    "generate_random_code",
    "calculate_gst_tax_rate",
    "ensure_target_audience_columns",
    "get_operations_board",
    "get_operations_kanban",
    "get_operations_tape_chart",
    "get_housekeeping_board",
    "validate_room_availability",
    "get_reservation_with_relations",
    "create_reservation",
    "check_in_guest",
    "check_out_guest",
    "reassign_room",
    "settle_folio_payment",
    "update_housekeeping_task",
]
