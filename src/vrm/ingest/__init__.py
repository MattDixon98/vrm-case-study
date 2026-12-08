"""Read an upload, clean and validate every row, and return only complete deals.

This is steps 1-2 of the pipeline in docs/part2-pipeline.md, without the storage.
Problems are handled by severity.

* Repair (warning): fixed, logged, loaded.
* Reject row (error): not loaded, logged, and the rest of its deal is dropped too
  ("never load part of a deal").
* Reject file: `FileRejected` is raised and nothing is returned.

The steps live in their own files, in the order they run.

* reading.py turns the file into one dict per row.
* rows.py cleans and checks each row on its own.
* checks.py runs the checks that need every row at once.
* validation.py runs rows.py then checks.py, and applies the file-level limits.
* hashing.py gives the content hash used to spot a repeat upload.
* results.py holds what comes back (IngestResult, FileRejected, Issue rows).
"""

from __future__ import annotations

from pathlib import Path

from vrm.ingest.hashing import content_hash
from vrm.ingest.reading import read_rows
from vrm.ingest.results import FileRejected, IngestResult
from vrm.ingest.validation import validate_rows

__all__ = ["FileRejected", "IngestResult", "content_hash", "ingest", "read_rows", "validate_rows"]


def ingest(path: str | Path) -> IngestResult:
  return validate_rows(read_rows(path))
