"""Expert edits to a finished run.

An expert's changes are kept in an append-only log beside the run (``log``), then
replayed onto the run's final graph with the same graph operations the pipeline uses
(``replay``) and exported as a separate edited result. The run itself never changes.
"""
