"""Lead desk: CSV import with duplicate prevention, phone search, prospect to lead conversion, pipeline stages,
assignment, notes and callbacks on PostgreSQL."""
from .desk import (DeskError, STAGES, add_note, assign, complete_callback, connect, convert, due_callbacks,
                   import_csv, pipeline_counts, schedule_callback, search, set_stage)
from .normalise import normalise_email, normalise_phone

__all__ = ["DeskError", "STAGES", "add_note", "assign", "complete_callback", "connect", "convert", "due_callbacks",
           "import_csv", "pipeline_counts", "schedule_callback", "search", "set_stage", "normalise_email",
           "normalise_phone"]
