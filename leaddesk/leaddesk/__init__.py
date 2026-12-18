"""Lead desk: CSV import with duplicate prevention, phone search, prospect to lead conversion, pipeline stages,
assignment, notes, callbacks and call recordings linked to the lead on PostgreSQL."""
from .desk import (DeskError, STAGES, add_note, assign, attach_recording, complete_callback, connect, convert,
                   due_callbacks, import_csv, pipeline_counts, recordings_for, rematch_recordings, schedule_callback,
                   search, set_stage)
from .normalise import normalise_email, normalise_phone

__all__ = ["DeskError", "STAGES", "add_note", "assign", "attach_recording", "complete_callback", "connect", "convert",
           "due_callbacks", "import_csv", "pipeline_counts", "recordings_for", "rematch_recordings",
           "schedule_callback", "search", "set_stage", "normalise_email", "normalise_phone"]
